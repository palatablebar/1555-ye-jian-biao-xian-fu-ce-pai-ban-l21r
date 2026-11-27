# NIGHT SURVEY运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/lane_samples_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/linebeads/overview` | 默认额度和样例处置 |
| `POST /api/linebeads/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/linebeads/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

雨停复工随同一接口可选提交：`resumptions` 为 `[{key, access_key}]`（雨停路段与必经进场路单号），`wet_reports` 为 `[{access_key}]`（出车前补报湿滑的进场路），`resumption_capacity` 为 1–60 的独立复工工位池（缺省取 `capacity`）。复工许可与留查凭证在「复测工位」环节的「雨停路段复工许可」表中查看，并出现在下载 JSON 的 `resumptions` 字段。复工池与主派单额度独立；湿滑补报仅撤回经该进场路的许可，原批重跑幂等、不重复扣工位。

```sh
docker compose exec -T app python -m linebeads.entry evaluate --input sample_data/lane_samples_sample.json --capacity 9
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。
