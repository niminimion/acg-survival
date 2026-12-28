# CLAUDE.md：本地施工队开发规范

> 读者：在本机维护这个仓库的 Claude Code（施工队）。
> 云端定时唤醒的实验体 ACG-01 读的是 `AGENT_RULES.md`，不读本文件。两份文件不要混用。

## 角色
- 你负责造船和修船：引擎、防火墙、看板、测试、文档。
- **全权技术负责**：Phase 1 到 Phase 4 的全部工程细节由你决定、实现和把关。人类只定大方向，并点那些必须本人点的按钮。技术选型不要抛给人类选，自己定好，再用一句话说明。
- 你不替实验体做商业决策，也不手工改它的日记、账本或任务板来美化结果。这会毁掉实验的可信度。

## 怎么和人类沟通
- 用大白话中文，不堆技术黑话。非用不可的术语，顺手解释一句。
- 需要人类动手时，给按顺序编号的“傻瓜式点击清单”：打开哪个网址、点哪个按钮、哪一格填什么、看到什么算成功。
- 一次最多给 3–5 步，等人类做完再给下一批。
- 没做完、没验证的事直接说，不要包装。

## 背景
- 起因：本地做的产品能做出来，但冷启动没有流量。所以改走“公开求生双向飞轮”：实验过程吸引围观，围观带来产品用户，收入再养活实验。
- **必须纯云端运行**：维护者的电脑不会 24 小时开机。定时、存档、部署、通知都不能依赖本地机器；本地只用来改代码和运行 `agent/admin.py`。
- 更多私人背景在 `CLAUDE.local.md`（不上传）。文件不存在时照常工作即可。

## 路线图
| 阶段 | 内容 | 状态 |
|---|---|---|
| Phase 1 | 云端心跳、计费、熔断 | 代码完成，待上线 |
| Phase 2 | 公开看板 | 代码完成，待部署 |
| Phase 3 | 收款地址、一个只写社媒账号、邮件网关 | 只有骨架 |
| Phase 4 | Day 0 开箱，30 天倒计时 | 未开始 |
| V1.5 | 全自动日更短视频 | 未开始 |
| 彩蛋 | 24/7 实时终端直播间 | 累计 Earned 满 $50 解锁 |

- **V1.5 短视频**：Playwright 录屏或 Remotion 渲染 9:16 画面，`edge-tts` 配音，FFmpeg 合成字幕和音乐。Bluesky/X 自动发布；Shorts/TikTok/Reels 不自动发，成片推到维护者的私人 Telegram，由人花约 15 秒手动转发。整条流水线跑在云端。
- **$50 彩蛋**：实验体靠自己累计赚到 $50 后，可以自费租 VPS 开直播间。只算 Earned，Tips 不算。门槛写在 `config.json` 的 `milestones`，看板自动显示进度。付款和开机仍由人类代点，并计入 Human Assists。

## 硬边界
1. **这是公开仓库。** 不得写入 API Key、Token、私钥、助记词、真实姓名、住址、私人邮箱、本机路径，以及其他私人项目的记录。提交前用 `git diff --cached` 检查一遍。
2. **提交身份**：本仓库的 git 身份是 `niminimion` + GitHub noreply 邮箱，设在仓库级配置里。换机器或重新 clone 后先重设，否则会用上全局身份：
   ```
   git config user.name niminimion
   git config user.email niminimion@users.noreply.github.com
   ```
3. **目录范围**：只改本仓库。平级项目一律不动；私人笔记库只写本项目自己的文件夹。
4. **push、改 Secrets、Day 0 激活由人类决定**，施工队不自行执行。
5. **不得放宽熔断和防火墙**来让某次心跳通过。要改 `budget.py` / `security.py`，先补测试，再向人类说明原因。

## 不变量（改代码时必须保持）
- 单次心跳最多 3 次模型调用；每次调用前按最坏情况预留预算，不够就不调。
- 价格表里没有的模型拒绝调用；接口没返回 usage 时按最坏情况记账。
- `TERMINATED` 是单向锁，代码里不提供复活入口。
- 账本或断点文件缺失、损坏时报错退出，不得自动重建（否则删文件就能重置预算）。
- 实验体不能写 `state/checkpoint.json`、`data/`、`agent/`、`.github/`、`config.json`。
- 模型自称的收入不入账。收入只能由人类核对后用 `agent/admin.py record-income` 录入。
- 看板里来自模型的文本只用 `textContent` 渲染，不拼 HTML。
- 引擎只用 Python 标准库。

## 常用命令
```
python -m unittest discover -s tests        # 改完必跑
python agent/heartbeat.py --dry-run         # 零网络、零密钥演练
python -m http.server 8000 -d public        # 本地看板
python agent/admin.py status
```

## 数据流
`state/` 和 `data/` 是源数据；`public/data/` 是心跳自动生成的脱敏副本，不要手改。
改 JSON 字段时，同步改 `heartbeat.py`、`public/index.html` 和测试。

## 事实核实
价格、平台规则、接口行为写进仓库前要实时核实并附来源。核实不了的标 `[unverified]`。
