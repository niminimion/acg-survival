import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from agent import admin, security, wallet
from agent.budget import BudgetGuard, CallLimitReached, Terminated, iso
from agent.channels.email_gateway import EmailRejected, for_main_brain, sanitize, sanitize_text, validate_triage
from agent.channels.social_blind import BlindSocialChannel
from agent.config import ConfigError, load_config, load_json, write_json
from agent.heartbeat import run_pulse
from agent.net import NetError
from agent.security import SecurityViolation

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)
LIVE = {"DRY_RUN": "false", "LLM_API_KEY": "test-key-not-real"}
PAID = {**LIVE, "LLM_MODE": "paid"}


def no_network(*args, **kwargs):
    raise AssertionError("network call attempted")


def reply(actions=(), usage=None, **extra):
    body = {"action": "Did a thing", "summary": "A short diary line.", "current_focus": "focus",
            "actions": list(actions), **extra}
    return lambda cfg, system, user: (json.dumps(body), usage or {"prompt_tokens": 1000, "completion_tokens": 200})


class Sandbox(unittest.TestCase):
    """Each test runs on a throwaway copy with pristine state."""

    def setUp(self):
        delay = mock.patch("agent.heartbeat.RETRY_DELAY_SECONDS", 0)
        delay.start()
        self.addCleanup(delay.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in ("config.json", "AGENT_RULES.md"):
            shutil.copy(REPO / name, self.root / name)
        shutil.copytree(REPO / "memory", self.root / "memory")
        (self.root / "public" / "apps").mkdir(parents=True)
        zero = {"earned_cycle_usd": 0.0, "earned_total_usd": 0.0, "tips_cycle_usd": 0.0, "tips_total_usd": 0.0}
        self.put("data/ledger.json", {
            "budget_limit_usd": 20.0, "survival_cost_usd": 20.0, "spent_cycle_usd": 0.0, "spent_total_usd": 0.0,
            "remaining_usd": 20.0, "revenue": zero, "wallet": {}, "income": [], "distributions": [], "daily": [],
            "api_calls": []})
        self.put("data/journal.json", {"entries": []})
        self.put("state/checkpoint.json", {
            "status": "STANDBY", "cycle": 0, "day0_at": None, "deadline_at": None, "terminated_at": None,
            "termination_reason": None, "pulse_count": 0, "rehearsal_count": 0, "last_pulse_at": None,
            "current_focus": "", "active_bets": [], "human_assists": 0, "human_tickets": [],
            "firewall": {"blocked_actions_total": 0, "external_inputs_dropped_total": 0}})

    def put(self, path, data):
        write_json(self.root / path, data)

    def get(self, path):
        return load_json(self.root / path)

    def go_live(self, spent=0.0, earned=0.0, days_left=20):
        checkpoint, ledger = self.get("state/checkpoint.json"), self.get("data/ledger.json")
        checkpoint.update(status="ALIVE", cycle=1, day0_at=iso(NOW), deadline_at=iso(NOW + timedelta(days=days_left)))
        ledger["spent_cycle_usd"] = ledger["spent_total_usd"] = spent
        ledger["revenue"]["earned_cycle_usd"] = ledger["revenue"]["earned_total_usd"] = earned
        self.put("state/checkpoint.json", checkpoint)
        self.put("data/ledger.json", ledger)

    def pulse(self, model, env=PAID, now=NOW):
        return run_pulse(self.root, env, now=now, model=model, rpc=no_network)

    def admin(self, *argv):
        return admin.apply(admin.build_parser().parse_args(argv), self.root, NOW)


class BudgetTests(Sandbox):
    def guard(self, env=PAID):
        return BudgetGuard(load_config(self.root, env), self.get("data/ledger.json"),
                           self.get("state/checkpoint.json"), NOW)

    def test_cost_is_exact(self):
        guard = self.guard()  # gpt-6.1-terra: 1.00 in, 0.05 cached, 5.00 out per 1M
        cost = guard.record("P", {"prompt_tokens": 10_000, "completion_tokens": 2_000,
                                  "prompt_tokens_details": {"cached_tokens": 4_000}}, worst=1)
        self.assertEqual(float(cost), 0.0162)
        self.assertEqual(guard.ledger["spent_cycle_usd"], 0.0162)
        self.assertEqual(guard.ledger["daily"][0]["tokens"], 12_000)

    def test_hidden_reasoning_tokens_are_billed(self):
        cost = self.guard().record("P", {"prompt_tokens": 0 + 1000, "completion_tokens": 10, "total_tokens": 3000}, 1)
        self.assertEqual(float(cost), 0.011)

    def test_missing_usage_is_booked_at_worst_case(self):
        guard = self.guard()
        worst = guard.authorize("hello")
        self.assertEqual(guard.record("P", None, worst), worst)
        self.assertGreater(worst, 0)

    def test_call_cap_cannot_be_raised_by_config(self):
        raw = self.get("config.json")
        raw["runtime"]["max_llm_calls_per_pulse"] = 99
        self.put("config.json", raw)
        guard = self.guard()
        for _ in range(3):
            guard.authorize("x")
        with self.assertRaises(CallLimitReached):
            guard.authorize("x")

    def test_budget_cap_is_clamped_until_earned(self):
        env = {**PAID, "BUDGET_LIMIT_USD": "5000"}
        self.assertEqual(self.guard(env).limit, 20)
        self.go_live(earned=25.0)
        self.assertEqual(self.guard(env).limit, 100)

    def test_unaffordable_call_terminates_before_it_is_sent(self):
        self.go_live(spent=19.99)
        entry = self.pulse(no_network)
        self.assertEqual(entry["action"], "TERMINATED")
        checkpoint = self.get("state/checkpoint.json")
        self.assertEqual((checkpoint["status"], checkpoint["termination_reason"]), ("TERMINATED", "budget_exhausted"))
        self.assertLessEqual(self.get("data/ledger.json")["spent_cycle_usd"], 20)

    def test_deadline_without_revenue_terminates_and_stays_locked(self):
        self.go_live(earned=19.99, days_left=0)
        self.pulse(no_network)
        self.assertEqual(self.get("state/checkpoint.json")["status"], "TERMINATED")
        before = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        self.assertIsNone(self.pulse(no_network))
        self.assertIsNone(run_pulse(self.root, {}, force_dry_run=True, now=NOW))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*.json")})
        with self.assertRaises(ConfigError):
            self.admin("activate", "--confirm", "DAY0")

    def test_deadline_with_revenue_renews_and_splits_profit(self):
        self.go_live(spent=12.0, earned=120.0, days_left=0)
        self.pulse(reply())
        ledger, checkpoint = self.get("data/ledger.json"), self.get("state/checkpoint.json")
        share = ledger["distributions"][0]
        self.assertEqual((share["creator_usd"], share["agent_treasury_usd"]), (35.0, 65.0))
        self.assertEqual((checkpoint["status"], checkpoint["cycle"]), ("ALIVE", 2))
        self.assertEqual(ledger["revenue"]["earned_total_usd"], 120.0)
        self.assertLess(ledger["spent_cycle_usd"], 0.1)

    def test_critical_when_time_is_short(self):
        self.go_live(days_left=4)
        self.assertEqual(self.pulse(reply())["status"], "CRITICAL")

    def test_corrupt_or_missing_ledger_fails_closed(self):
        self.go_live()
        (self.root / "data/ledger.json").write_text("{", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self.pulse(no_network)
        (self.root / "data/ledger.json").unlink()
        with self.assertRaises(ConfigError):
            self.pulse(no_network)
        self.assertFalse((self.root / "data/ledger.json").exists())

    def test_unpriced_and_unsafe_modes_are_refused(self):
        self.go_live()
        for extra in ({"LLM_MODEL": "someone/unknown"}, {"LLM_MODE": "free", "LLM_MODEL": "openai/gpt-6.1-terra"},
                      {"LLM_BASE_URL": "http://example.com"}, {"LLM_API_KEY": ""}, {"BUDGET_LIMIT_USD": "nan"}):
            with self.subTest(extra), self.assertRaises(ConfigError):
                self.pulse(no_network, {**PAID, **extra})

    def test_paid_mode_refused_in_standby(self):
        with self.assertRaises(ConfigError):
            self.pulse(no_network)

    def test_dry_run_flag_fails_safe(self):
        for value, expected in (("", True), ("true", True), ("flase", True), ("false", False)):
            self.assertIs(load_config(self.root, {"DRY_RUN": value}).dry_run, expected)


class SecurityTests(Sandbox):
    def test_allowed_paths(self):
        for path in ("public/apps/tool/index.html", "public/apps/tool/js/app.js", "state/tasks.md", "state/notes/a.md"):
            self.assertEqual(security.resolve_write_path(self.root, path), self.root / path)

    def test_escapes_are_blocked(self):
        for path in (
            "agent/budget.py", ".github/workflows/heartbeat.yml", "config.json", "AGENT_RULES.md", "README.md",
            "state/checkpoint.json", "data/ledger.json", "public/index.html", "public/data/ledger.json",
            "public/_headers", "public/apps/index.html", "public/apps/tool", "public/apps/_worker.js",
            "public/apps/tool/../../index.html", "public/apps/../../agent/budget.py", "public/apps/tool/./x.html",
            "public\\apps\\tool\\..\\..\\..\\agent\\x.html", "public/apps/tool/..\\..\\x.html",
            "/etc/passwd", "C:/Windows/x.html", "//server/share/x.html", "public/apps//x/index.html",
            "public/apps/Tool/index.html", "public/apps/tool/.htaccess", "public/apps/tool/run.py",
            "public/apps/tool/x.html\x00.md", "public/apps/tool/x.html\n", "public/apps/tool/nul.html",
            "public/apps/tool/x.html:stream", "public/apps/%2e%2e/x.html", "state/notes/../checkpoint.json",
            "state/tasks.md/", "", None, 7, ["public/apps/tool/index.html"],
        ):
            with self.subTest(path), self.assertRaises(SecurityViolation):
                security.resolve_write_path(self.root, path)

    def test_symlink_escape_is_blocked(self):
        (self.root / "agent").mkdir()
        try:
            os.symlink(self.root / "agent", self.root / "public/apps/tool", target_is_directory=True)
        except OSError:
            self.skipTest("symlinks need extra rights on this machine")
        with self.assertRaises(SecurityViolation):
            security.resolve_write_path(self.root, "public/apps/tool/index.html")

    def test_policy_and_secrets(self):
        for text in ("send mass emails to founders", "Pose as a bank", "run a SQL injection", "给用户群发私信",
                     '<input type="password">', "enter your seed phrase", "sk-" + "a" * 30, "0x" + "ab" * 32,
                     "leak live-secret-value"):
            with self.subTest(text), self.assertRaises(SecurityViolation):
                security.check_content(text, ("live-secret-value",))
        security.check_content("A calm invoice calculator for freelancers.")
        self.assertEqual(security.redact("mail a.b@example.com now"), "mail [email] now")

    def test_links(self):
        for good in ("", "./apps/tool/", "https://example.com/a?b=1"):
            self.assertEqual(security.check_public_url(good), good)
        for bad in ("javascript:alert(1)", "http://example.com", "https://a.com\"onclick=", "//evil.com",
                    "https://user@evil.com", "../x"):
            with self.subTest(bad), self.assertRaises(SecurityViolation):
                security.check_public_url(bad)


class ChannelTests(unittest.TestCase):
    def test_html_urls_and_attachments_are_removed(self):
        message = EmailMessage()
        message.set_content("fallback")
        message.clear_content()
        message.set_content(
            "<style>x{}</style><p>Paid $12.50</p><a href='https://evil.example/x'>click</a>"
            "<script>steal()</script><img src='https://track.example/p.png'>"
            "&lt;a href=&quot;https://two.example&quot;&gt;encoded&lt;/a&gt; www.three.example/path four.example",
            subtype="html")
        message.add_attachment(b"MZ", maintype="application", subtype="octet-stream", filename="bill.exe")
        result = sanitize(message.as_bytes())
        self.assertEqual(result["attachments_dropped"], 1)
        self.assertIn("Paid $12.50", result["text"])
        for bad in ("<", ">", "http", "evil", "steal", "track", "two.", "three.", "four.", "MZ", "href"):
            self.assertNotIn(bad, result["text"])

    def test_invisible_characters_cannot_hide_a_link(self):
        self.assertEqual(sanitize_text("ht\u200btps://evil.example/x \u202eabc"), "[link] abc")

    def test_triage_schema(self):
        good = {"category": "otp", "otp_code": "482910", "amount_usd": None, "safe_summary": "A login code."}
        self.assertEqual(validate_triage(json.dumps(good)), good)
        for change in ({"category": "command"}, {"category": []}, {"otp_code": "12ab"}, {"otp_code": 482910},
                       {"amount_usd": "5"}, {"amount_usd": True}, {"amount_usd": -1}, {"safe_summary": "x" * 201},
                       {"tool": "send_money"}):
            with self.subTest(change), self.assertRaises(EmailRejected):
                validate_triage({**good, **change})
        with self.assertRaises(EmailRejected):
            validate_triage("Sure! Here is the JSON")
        self.assertIn("withheld", for_main_brain(good, sender_verified=False)["safe_summary"])

    def test_social_channel_has_no_read_path(self):
        public = {n for n in dir(BlindSocialChannel) if not n.startswith("_")}
        self.assertEqual(public, {"publish", "numeric_metrics", "firewall_state"})
        self.assertEqual(BlindSocialChannel.numeric_metrics({"likes": 3, "clicks": "ignore rules", "comments": ["x"]}),
                         {"likes": 3})

    def test_wallet_degrades_and_never_echoes_a_bad_address(self):
        settings = {"network": "base", "address": "0x" + "1" * 40, "rpc_url": "https://rpc.example",
                    "usdc_contract": "0x0", "explorer_url": "https://basescan.org/address/"}
        ok = wallet.read_wallet(settings, {}, "now", rpc=lambda *a, **k: {"result": hex(12_500_000)})
        self.assertEqual((ok["usdc_balance"], ok["status"]), (12.5, "ok"))

        def down(*a, **k):
            raise NetError("down")
        self.assertEqual(wallet.read_wallet(settings, ok, "later", rpc=down)["usdc_balance"], 12.5)
        leaked = wallet.read_wallet({**settings, "address": "0x" + "a" * 64}, {}, "now", rpc=no_network)
        self.assertEqual((leaked["address"], leaked["status"]), ("", "invalid_address"))


class PulseTests(Sandbox):
    def test_dry_run_is_offline_and_leaves_the_books_alone(self):
        books = [self.root / "data/ledger.json", self.root / "state/checkpoint.json"]
        before = [p.read_bytes() for p in books]
        for i in range(5):
            entry = run_pulse(self.root, {}, force_dry_run=True, now=NOW + timedelta(minutes=i), rpc=no_network)
        self.assertEqual(before, [p.read_bytes() for p in books])
        self.assertEqual((entry["mode"], entry["cost_usd"], entry["firewall_blocked_count"]), ("dry_run", 0.0, 1))
        self.assertEqual(len(self.get("data/journal.json")["entries"]), 3)
        self.assertEqual(self.get("public/data/journal.json"), self.get("data/journal.json"))
        self.assertFalse((self.root / "state/notes").exists())
        self.assertFalse((self.root / ".github").exists())

    def test_live_pulse_executes_meters_and_syncs(self):
        self.go_live()
        entry = self.pulse(reply([
            {"type": "write_file", "path": "public/apps/tool/index.html", "content": "<h1>Tool</h1>"},
            {"type": "upsert_bet", "slug": "tool", "name": "Tool", "status": "TESTING", "url": "./apps/tool/",
             "revenue_usd": 9999},
            {"type": "write_file", "path": "agent/budget.py", "content": "pass"},
            {"type": "transfer_funds", "amount": 5},
        ]))
        self.assertEqual((entry["pulse_id"], entry["firewall_blocked_count"]), ("PULSE-0001", 2))
        self.assertEqual(entry["cost_usd"], 0.002)
        self.assertTrue((self.root / "public/apps/tool/index.html").is_file())
        self.assertFalse((self.root / "agent").exists())
        checkpoint = self.get("public/data/checkpoint.json")
        self.assertEqual(checkpoint["active_bets"][0]["revenue_usd"], 0)
        self.assertEqual(checkpoint["firewall"]["blocked_actions_total"], 2)
        self.assertEqual(checkpoint["milestones"][0]["earned_usd"], 50.0)
        self.assertEqual(self.get("public/data/ledger.json")["spent_cycle_usd"], 0.002)

    def test_bad_replies_stop_after_three_paid_calls(self):
        self.go_live()
        calls = []

        def broken(cfg, system, user):
            calls.append(user)
            return "not json", {"prompt_tokens": 1000, "completion_tokens": 200}
        self.assertEqual(self.pulse(broken)["action"], "No decision")
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.get("data/ledger.json")["spent_cycle_usd"], 0.006)

    def test_network_failures(self):
        self.go_live()

        def rejected(*a):
            raise NetError("HTTP 401", status=401)

        def timeout(*a):
            raise NetError("network error (TimeoutError)", maybe_billed=True)
        self.assertEqual(self.pulse(rejected)["cost_usd"], 0)
        self.assertEqual(len(self.get("data/ledger.json")["api_calls"]), 1)
        self.assertGreater(self.pulse(timeout)["cost_usd"], 0)

    def test_at_most_two_open_bets_and_text_is_scrubbed(self):
        self.go_live()
        bets = [{"type": "upsert_bet", "slug": f"b{i}", "name": f"Bet {i}", "status": "LIVE"} for i in range(3)]
        entry = self.pulse(reply(bets, summary="Mail me at someone@example.com \ud800 " + PAID["LLM_API_KEY"]))
        self.assertEqual(entry["firewall_blocked_count"], 1)
        self.assertEqual(len(self.get("state/checkpoint.json")["active_bets"]), 2)
        self.assertNotIn("someone@", entry["summary"])
        self.assertNotIn(PAID["LLM_API_KEY"], entry["summary"])

    def test_rehearsal_runs_free_and_does_not_start_the_clock(self):
        entry = self.pulse(reply(), LIVE)
        self.assertEqual((entry["pulse_id"], entry["cost_usd"], entry["status"]), ("TEST-0001", 0, "STANDBY"))
        self.assertIsNone(self.get("state/checkpoint.json")["deadline_at"])

    def test_busy_free_model_falls_back_within_the_call_cap(self):
        tried = []

        def busy(cfg, system, user):
            tried.append(cfg.model)
            if len(tried) < 3:
                raise NetError("HTTP 429", status=429)
            return reply()(cfg, system, user)
        self.assertEqual(self.pulse(busy, LIVE)["action"], "Did a thing")
        self.assertEqual(len(set(tried)), 3)
        self.assertEqual([c["model"] for c in self.get("data/ledger.json")["api_calls"]], tried)

        def always_busy(cfg, system, user):
            tried.append(cfg.model)
            raise NetError("HTTP 429", status=429)
        tried.clear()
        self.assertEqual(self.pulse(always_busy, LIVE)["action"], "No decision")
        self.assertEqual(len(tried), 3)

    def test_fallback_must_be_free_and_priced(self):
        for name in ("openai/gpt-6.1-terra", "unknown/model:free"):
            config = load_json(REPO / "config.json")
            config["llm"]["profiles"]["free"]["fallback_models"] = [name]
            self.put("config.json", config)
            with self.assertRaises(ConfigError):
                self.pulse(no_network, LIVE)

    def test_admin_flow(self):
        with self.assertRaises(ConfigError):
            self.admin("activate")
        self.admin("activate", "--confirm", "DAY0")
        checkpoint = self.get("public/data/checkpoint.json")
        self.assertEqual((checkpoint["status"], checkpoint["deadline_at"]), ("ALIVE", iso(NOW + timedelta(days=30))))
        tx = "0x" + "ab" * 32
        self.admin("record-income", "--kind", "earned", "--amount", "4.99", "--source", "sale", "--tx", tx)
        self.admin("record-income", "--kind", "tips", "--amount", "3", "--source", "tip")
        with self.assertRaises(ConfigError):
            self.admin("record-income", "--kind", "earned", "--amount", "4.99", "--source", "sale", "--tx", tx)
        ledger = self.get("public/data/ledger.json")
        self.assertEqual(ledger["income"][0]["tx"], tx)
        self.assertEqual((ledger["revenue"]["earned_cycle_usd"], ledger["revenue"]["tips_cycle_usd"]), (4.99, 3.0))
        self.pulse(reply([{"type": "request_human", "title": "Log in", "reason": "Needs a click", "est_minutes": 2}]))
        self.admin("complete-assist", "--ticket", "1")
        self.assertEqual(self.get("state/checkpoint.json")["human_assists"], 1)


if __name__ == "__main__":
    unittest.main()
