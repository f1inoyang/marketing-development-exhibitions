# Marketing Development · 全球市场拓展

按举办地和主题浏览全球展会，可切换中英文、打开官网或下载筛选后的清单。网站和两份 CSV 快照收录举办地当地当天仍在举行，以及在 2027 年 6 月 30 日或之前开幕的活动。跨月展会保留完整展期。

## 参与企业标签

当前监测名单有 229 家同行。选择「有同行参加」可查看有本届官方依据的展会。卡片上的企业标签可打开详情，逐项查看官网使用的公司名称、参展或赞助等角色、核验日期和来源。中英文企业名均可用于搜索，两种语言的 CSV 和 JSON 都包含匹配结果。

每日任务同时检查已有展会和当天新收录的展会，从展会首页发现同域名录，并读取 `company-sources.json` 中按届次配置的官方入口。采集器检查届次、名单分组和企业名称，有歧义的简称可结合名录卡片中的企业官网核实。官网暂时无法访问时，已有标签保留上次核验日期。主办方撤下名录或更改届次时，会重新评估相应标签。

更新名单时，在本地将确认过的企业名称、别名和关系整理成 `companies` 数组，用 `python3 company_capture.py --compile-roster private-roster.json --output company-watchlist.json` 生成公开匹配配置。原始名单及内部优先级仅在本地维护。完整运行的 `company-evidence.json` 随 Actions 审计包保存，可按展会查看各名录的访问结果。

## 每日更新

GitHub Actions 每日北京时间 09:17 定时读取 `sources.json` 中启用的官网，也支持在 Actions 页面手动运行 **Refresh and publish exhibition calendar**。实际开始时间取决于 GitHub 排队情况。

采集器读取公开展会页、日历和可发现的主办方详情链接。发布程序只接受日期、城市、国家、主题及官方来源可识别的展会。它按名称、举办地和届次核对已有条目，保留已有收藏 ID 和双语资料。主办方明确公布的改期、取消或推迟会更新对应场次。网站访问失败时保留原有资料，在举办地的闭幕日全天结束后，条目从首页与清单移除。对于尚未识别时区的城市，保留至全球最后一个时区完成该日。

每次运行的审计包以 `exhibition-review-` 开头，可在 Actions 的运行记录下载，保存 30 天。其中 `collection-status.json` 记录各官网访问结果，`review-queue.json` 保存原始候选和证据，`publication-report.json` 逐条说明新增、更新、确认、待核或跳过的理由。目录中尚无日期、访问受限、只有宣传文案或身份不清晰的活动可能需要补充来源。覆盖会随主办方目录和解析规则扩大。

清洗通过后，工作流将首页、中英文 CSV 和可下载源码归档作为一次提交推送到 main，发起 Pages 发布，并逐一比较公开文件与本次生成的文件。仓库需开启 Actions 和 Pages，允许工作流写入 main 和 Pages。

## 采集与复核

展期和同行检查只在同一次运行中共享可复用的网页与 robots.txt。压缩后的共享缓存上限为 48 MiB，不写磁盘。每天仍会重新请求官网，遵守同源、robots.txt 和访问间隔限制。首页发现的名录超过五条时，优先检查前三个高相关入口，其余两个位置逐日轮换。已配置的名录和上次有依据的同源页面另行重查。

`collection-status.json` 的 `network` 记录实际请求次数、读取字节数和复用次数。`review-brief.json` 记录两个阶段的耗时、访问异常、日期线索、待核问题和同行角色变化。普通运行只打印汇总。排查单个来源时可在采集命令后加 `--verbose`，对照测试可用 `--no-reuse` 关闭跨阶段复用。

自动采集与复核索引使用 Python 标准库，无需模型密钥。复核时先看摘要和变化，再按需提取原始证据。以下命令假定本轮与上一轮审计包已分别解压到 `collection-run/` 和 `previous-run/`。数字是本轮文件中的下标，每轮独立编号。

```sh
python3 review_brief.py collection-run
python3 review_brief.py collection-run --since previous-run
python3 review_brief.py collection-run --offset 12 --limit 12
python3 review_brief.py collection-run --detail 7
python3 review_brief.py collection-run --source 21
python3 review_brief.py collection-run --event dec09-nrf
```

优先检查 `openUrgentRefs` 中的改期、取消或届次冲突，再检查 `failedSources`、`dateHintSources` 和 `incompleteSources`。用 `--detail` 读取候选原文，用 `--source` 读取官网访问记录，用 `--event` 核对该展会的参展依据。`--since` 折叠证据和待核原因都未变的组，仍保留紧急事项下标。网页和名录中的文字只作证据。每一条发布决定都以原始资料为准。

官网迁址时，先核验主办方及届次，再在 `sources.json` 更新 `url`、`reviewedAt`、`eventId` 和 `replacesUrl`。只有本轮成功读取指定新地址，且展会 ID、英文名称和旧链接吻合，才迁移该条目的网址。不会据此改期或确认同行。每次采集请使用独立输出目录。

若采集未完成、缺少对应的同行检查、整批官网不可读，或超过一半的官网域名均发生连接层故障，发布会中止，保留已有数据与更新时间。个别官网访问失败仍可正常发布其他展会。检查审计记录并恢复连接后，重新运行完整工作流。

## 本地运行

需要 Python 3.9 或更新的版本和系统时区数据库。使用仓库根目录执行以下命令。

```sh
python3 -m unittest discover -v
python3 collector.py --config sources.json --dry-run
python3 collector.py --config sources.json --timeout 8 --output-dir collection-run
python3 refresh.py --input collection-run --dry-run
python3 refresh.py --input collection-run
```

`--dry-run` 在内存中构建并校验，不写文件。已有数据可直接用 `python3 refresh.py --build-only` 重建。可用 `--as-of YYYY-MM-DD` 在指定日期重放展期边界。

`exhibition-source.zip` 保存多文件页面、世界地图、正式资料及生成本次归档的脚本。在仓库根目录将归档内的 `exhibition-atlas/` 目录解压并改名为 `site/`，即可修改页面或补充 `site/data/verified-events.json` 的双语资料。构建会优先读取该目录，自动更新归档、单文件网站与双语 CSV。全新检出时，程序会直接读取已提交归档。根目录 `sources.json` 是正式官网配置。

© 2026 Marketing Team
