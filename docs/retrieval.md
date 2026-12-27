# 科研记忆检索与评估

单个项目沿用 `--recall`，比较课题用 `--discover`。入口只读，不创建索引、联网、写入进度或扫描会话。示例从仓库根目录运行，Python 3.11 及以上即可。

开始新任务时用 `--experience` 检查可复用的条件和风险。查判断变化时用 `--project Film --decision` 列出 ID，再用 `--decision <ID>` 查看修订链。详见[主动召回与科研判断](decisions.md)。

## 查询

```sh
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --project Film --recall "生产段 分子动力学"
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --discover "分子动力学" --scope Film Powder --top-k 5
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --discover "分子动力学" --related
```

将示例名称换成登记的项目名或别名。完整问题由助手提炼成少量检索词。中文概念之间留空格，如 `分子动力学 零跳跃`。脚本不会自动理解整句、因果或否定。

- `--recall` 限定一个项目或工作区，最多 480 字符。同等匹配最多列出三个位置，保留歧义。可增加材料、轮次或文件名中的关键词。
- `--discover` 省略 `--scope` 时检索项目首页登记的全部项目。指定项目时先验证名称，同一项目的别名只算一次。任何名称无法解析都会停止。默认展示 5 条，可选 1 至 10 条。最多 1200 字符，受本地字符预算和 `--max-chars` 限制。过长的结果可缩小范围后重查。
- 返回项目、相对项目目录的文件名、行号、标题、匹配类别和原文摘录。省略链接和裁切处用省略号标示。候选来自总览及其同级 `主题`、`功能`、`topics`、`features`、`methods` 下的直接 Markdown 文件。复用已有的摘要分隔符、历史标题及归档状态过滤。不会递归扫描其他目录。标题和文件名命中可指向该节开头，引用前应回读相应段落。
- 当前笔记也可能没有更新。要确认事件日期和证据，继续用 `--project Film --lookup "关键词" --date 2026-06-18`，按实际日期替换示例。实时任务状态需要核查实际系统。无匹配仅覆盖这次检查的范围。
- 同一条结果的全部检索词必须在同一正文行或其标题、文件名中得到支持。项目内优先原词、其次别名。相同项目、文件和标题只保留最高排名的一条。跨项目先按相关性展示各项目第一条，再展示第二条，有空位时继续按排名补充。多次出现的相同章节名可能合并，核对时用行号区分。

## 个人术语

将可选的 `terminology.toml` 放在传入的配置文件旁边。原有配置无须迁移。移走该文件即可恢复原有单项目字面检索。词表缺失时跨项目检索仍能按字面查找。错误词表会阻止这两种查询，不影响项目接续、日期查找和记录流程。个人词表与私人评估题均保存在通用仓库外。

```toml
[terms.md]
canonical = "MD"
aliases = ["Molecular Dynamics", "分子动力学"]
related = ["扩散系数", "均方位移"]
```

`canonical` 和 `aliases` 双向等价，按最长已知短语组合。`related` 仅在显式 `--discover --related` 时单向扩展一次，结果标为 `[related]` 并排在直接证据之后。相关性不能证明概念等价。默认的 `[alias]` 表示使用了术语别名，`[literal]` 表示原词经格式归一化后直接命中。

检索使用 Unicode NFKC、大小写折叠、空白与英文字母间部分连字符归一化。不要把大小写敏感的化学实体或歧义缩写当成唯一标识。保留化学计量、轮次和编号，并回读原始拼写。一个归一化别名只能属于一组。可参考[合成题词表](../benchmarks/retrieval_terms.toml)。

## 复现评估

```sh
python -B -X utf8 benchmarks/retrieval.py --split dev
python -B -X utf8 benchmarks/retrieval.py --split holdout
python -B -X utf8 benchmarks/retrieval.py --split all --mode cli
python -B -X utf8 benchmarks/retrieval.py --split all --config ../notes/scientific-research-agent/config.local.toml --cases ../notes/scientific-research-agent/benchmarks/retrieval.local.json
```

默认只评估开发集。合成库在临时目录内创建并自动清理。私人题必须同时指定两个路径，不复制项目。私人 JSON 只含题目、范围和来源标签，格式如下。

```json
{"cases":[{"id":"P01","split":"dev","scope":["Film"],"query":"分子动力学","expected":["Film/topics/Transport.md#Production"]}]}
```

`scope` 使用项目主名称，空数组表示全部项目。`expected` 用主名称、相对文件、原始标题标识，正文无标题时省略井号和标题。空数组用于负例。题目 ID、范围和标注章节会在评估前检查。笔记改名或原结论退出当前范围时先审查标注，不能直接将缺失章节计作命中。

| 模式 | 计算方式 |
|---|---|
| baseline | 原有单项目字面检索，按项目表顺序汇总每个项目的最高等级候选 |
| terms | 加入格式、词边界和术语处理，仍按项目汇总同等级候选 |
| ranked | 对全部候选统一排序并按章节去重 |
| discover | 排序后增加跨项目展示配额 |
| cli | 逐题在隔离进程运行实际命令，检查展示的来源、行号、并列候选和输出长度 |

前四种模式以正确章节为单位，前五个不同来源参与计分。Hit@1 和 Hit@3 统计至少命中一个预期来源的问题比例，Recall@5 是每题找回的标注来源比例的平均值，MRR@5 是第一个正确排名倒数的平均值。负例单独计算误报率。P95 为进程内检索耗时，不含配置加载和解释器启动。`incomplete_or_false` 列出漏召回或误报的题号。

`--mode cli` 单独运行。一个指定项目走 `--recall`，其余走 `--discover`。该模式测量含进程启动的耗时，`ties` 表示只列位置、仍需消歧，`incomplete` 表示未展示全部预期来源。命中章节和位置不保证科学回答正确。小样本回归成绩不能作为开放问题的准确率估计。
