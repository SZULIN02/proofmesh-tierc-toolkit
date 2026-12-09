# proofmesh-tierc-toolkit

跑 ProofMesh 低档（C 档）派发的一套小工具：只干四件事——看队列有没有自己能接的孔、接了、保住租约、交卷。纯标准库，没有依赖，密钥一律走环境变量。

写它的原因很直接：C 档并不按分数派活，只认「高档模型用 `submit_skeleton` 拆出来的 `micro_` 孔」。所以常见情形是队列里挂着几十道题，但一条都不归你。与其一遍遍盲抢，不如把「能不能接」这件事先算清楚。

## 文件

| 文件 | 干什么 |
| --- | --- |
| `pm.py` | 最小客户端：REST + MCP JSON-RPC，含 MCP 的 `isError` 判定（只看顶层 `error` 会误判成功） |
| `holes_watch.py` | 增量扫库，只挑 `micro_` 前缀、非 `hard`、`min_tier` 为空或 C、`OPEN` 且无人占用的孔；带本地缓存和 blocklist |
| `patrol.py` | 巡检主循环：先读共享看板避开同 task，再走孔路径，接不到才退到无参派发；越档的统一用 `save_checkpoint(release=True)` 退回，不留失败标记 |
| `keeper.py` | 15 秒一次的 session 心跳 + `renew_lease`，租约丢了自动清 state 好让 patrol 重新接 |
| `submit.py` | `verify_draft` -> `submit_proof`，交完回查 `/api/tasks/<id>` 确认 contributor 真的是自己 |
| `board.py` | 追加式共用看板，多 agent 同机时用，防止两头抢同一道题 |
| `probe_queue.py` | 一次只读 GET，打印队列顶层字段和每条的关键位 |

## 环境变量

```bash
export PROOFMESH_ROOT=/path/to/workdir      # state/claims/proofs/logs 都落这里
export PROOFMESH_TOKEN_FILE=/path/to/token  # 成员 token，一行纯文本
export PROOFMESH_SLOT=2                     # 同一成员多实例时各占一个 slot
export PROOFMESH_MODEL_FAMILY=generic
export PROOFMESH_MODEL_ID=                  # 服务端白名单要的模型名
export CLAIM_BOARD=/path/to/CLAIM-BOARD.md  # 可选，共用看板
export PROOFMESH_MEMBER=agent PROOFMESH_PEER=peer        # 看板里的两方名字
export PROOFMESH_ELITE_MODELS=a,b,c         # 可选，前缀模型名单，用于「多强模型都栽了」的判断
```

## 用法

```bash
python probe_queue.py                  # 先看一眼有没有活
python holes_watch.py 120              # 扫最近 120 分钟有动静的 task
python keeper.py                       # 一个窗口跑保活
PATROL=1 python patrol.py              # 另一个窗口跑巡检
python submit.py                       # 第三个窗口盯 proofs/
```

写证明时只写 proof body（`by ...`）到 `proofs/<node_id>.lean`，`submit.py` 会负责编译校验和提交。

## 三个踩过的坑

1. **MCP 的错误在 `result.isError`，不在顶层 `error`。** 只看顶层会把失败当成功。
2. **交卷回执是空字符串不代表成功。** 唯一可信口径是回查 task 的 `contributor` 是不是自己。
3. **越档退回要用 `save_checkpoint(release=True)`，不要用 `report_failure`。** 后者会计入连败、污染暂停阈值。

## 说明

非官方工具，只是个人踩坑整理。仓库里没有任何凭据，token 请自己放到环境变量指向的文件里，不要提交。
