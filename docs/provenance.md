# 从历史计算查代码版本

先明确要核查的是交付包里的文件、作业提交，还是运行时实际导入的代码。`scripts/provenance.py` 从本机保存的输入包、提交回执和 Git 对象建立快照，既能按作业反查，也能从一次代码改动筛选值得核查的历史输入。它不连接集群，不触发补算。

## 查一次历史记录

在仓库根目录运行。示例中的名称、路径和哈希均为虚构，使用前替换成实际值。需要 Python 3.11 或更高版本和本地 Git。常规查询读取上次建立的快照。指定提交时还会读取相应的本地 Git 对象。

```sh
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --project Film --run epoch1
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --job 12031
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --repo Engine --change d20ea63
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --repo Engine --file src/engine/step.py --commit d20ea63
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --compare 60e35b7d 32dbd2ab
```

- `--project` 精确匹配项目目录名。`--run` 匹配包名、批次号、项目、暂存路径或压缩包哈希的片段。`epoch1` 这样的查询精确匹配轮次。`--job` 精确匹配作业号。不同集群可能复用同一号码，核对原始回执。
- `--repo Engine --change <提交>` 比较该提交与第一父提交的 Python 文件。`before` 或 `after` 表示已观察到的文件与一侧内容相符。`other` 表示两边都不同。`mixed` 表示多文件或多副本给出不同信号。`same-content` 表示两侧源码相同或只有换行差异。`unobserved` 表示没有可比文件。输出保留没有覆盖的路径数量。新增、删除和改名的文件不能凭缺失来判定版本。
- `--repo Engine --commit <提交>` 筛选该仓库所有已映射文件均相符的包。加上 `--file <仓库相对路径>` 后，只要该路径有一个副本匹配就会返回，同时列出其他副本。单独使用 `--file` 可核对每个副本的 SHA-256 和候选提交。`--change` 也可用该参数限定一个文件。使用至少七位、能在本地唯一解析的提交哈希。
- `--compare` 接受两个至少八位且能唯一定位的压缩包 SHA-256 前缀。按包内路径比较所有 Python 文件，包括未映射的启动脚本。输出零差异时仍需另查参数、权重、输入结构和提交脚本。
- 不带筛选参数时看覆盖统计。加 `--json` 查看完整候选、路径、未覆盖文件和回执来源。查询没有命中只说明当前范围未找到证据。快照时间以 UTC 显示。结果或代码更新后需显式重建。

## 如何判断证据

| 证据 | 能说明什么 | 仍需核查 |
|---|---|---|
| `bytes`、`eol` | 映射范围内字节完全相同，或仅将 CRLF 转为 LF 后相同 | 其他文件、未跟踪修改、解释器、动态导入和环境 |
| 最近候选 | 在已映射路径中，出现差异或缺失的路径数最少 | 本地补丁和打包时生成的文件。并列候选和差异清单见 JSON |
| `Reference only` | 指定笔记段落中存在提交号及指定的其他标识 | 回读原文，区别本地准备、部署、运行与计划 |
| `Registered path`、`Same batch result` | 登记路径和记录状态，或同项目同轮次的四项批次标识一致 | 同批次的多个变体可能共享结果。状态可能过期 |
| `Directory clue only` | 暂存包旁边有同名远程目录的提交记录 | 该记录没有绑定压缩包内容 |
| `Receipt SHA-256 match` | 提交回执中的输入哈希和包的实际哈希一致 | 任务是否启动、完成以及运行时使用的源码 |

即使只有一个兼容提交，也只能确认已检查的文件在本地可见历史里与它相符。当前分支、部署记录、模型版本和配置版本都不能证明某次计算实际导入的源码。判断修复是否影响结果时，需核对相关代码路径是否执行、作业与产物是否相符，并检查对应科学条件。单独保留重试记录，避免以最后一次状态覆盖原始提交。

## 初次设置与重建

将 `provenance.local.toml` 放在个人配置旁，保存在公共仓库以外。现有 `config.local.toml` 无须修改。路径相对于这份新文件。`roots` 只填同意一起索引的项目父目录。需要隔离的资料使用独立的配置和快照。

```toml
roots = ["../experiments"]
extra_inputs = [
  { path = "../staging/Batch_retry_input/inputs.zip", project = "Film", epoch = "epoch1" },
]

[repositories.Engine]
path = "../engine"

[repositories.Engine.prefixes]
"runtime/engine/" = "src/engine/"

[repositories.Engine.files]
"_portable_step.py" = "src/engine/step.py"

[repositories.Controller]
path = "../controller"

[repositories.Controller.prefixes]
"runtime/controller/" = "controller/"
```

```sh
python -I -B -X utf8 scripts/provenance.py --config ../private/provenance.local.toml --build
```

仅 `--build` 创建或替换同目录的 `provenance.local.index.json`。其中含本地路径、提交号、哈希、任务标识和状态。请勿共享或提交。重建失败时保留上次的快照。配置内容变更后查询会提示重建。常规查询不重新扫描原始包或检测笔记变更。移走上述两个私人文件即可停用追溯。

预览版 v1 快照未区分部分跨项目路径和失败回执。查询只接受 v2。原有预览用户请检查暂存包的项目与轮次，再用 `--build` 从原始资料重建。无需迁移个人笔记。

### 可选的笔记证据

只登记核实过的短段落。下例指定的行中须实际出现该提交号和作业号。也可加 `archive_sha256` 指定同段出现的完整输入包哈希。`project` 由维护者指定。限定项目或作业的查询会排除没有相应标识的引用。笔记引用提供复查入口，不会把作业绑定到代码。若只记录了代码改动，可以省略项目、作业和包哈希。

```toml
[[references]]
repository = "Engine"
project = "Film"
commit = "d20ea63"
path = "../notes/Run.md"
first = 14
last = 17
job = "12031"
```

脚本核对一到二十行内的标识，保存路径、行号及按 LF 拼接的段落哈希。正文留在原笔记。标识丢失或行号漂移时，先检查证据再更新配置。

## 输入和边界

- 默认读取 `<root>/<project>/runs/epoch*/delivery/*/*_input/inputs.zip`，并检查 `runs/submission_index.json` 在对应交付目录登记的路径，兼容两层轮次目录。项目内的证据路径不允许经由目录联接或符号链接重定向。
- `extra_inputs` 逐份列出本机暂存包。指定项目和轮次后，内容与该范围内唯一一个项目包完全相同才合并。若仅四项批次标识相同，则保留为独立变体并标记 `staging only`。若只提供路径字符串，标为 `external`，不会关联项目回执。
- 输入包使用 `transfer_manifest.json`，包含 `schema = 1`、`kind = "inputs"` 和 `files` 数组。每项有 `path`、`size` 和小写 `sha256`。核对完整目录和大小，逐项校验用于判断的 `.py`、`batch.json` 和 `submission_plan.json`。不会解压到磁盘、运行包内代码或校验其他科学数据内容。单份 ZIP 上限 512 MiB，最多两万项。单份读取的成员或元数据文件上限 8 MiB，单包选读合计上限 128 MiB。
- 只配置确认可对应到仓库的源码。`prefixes` 按完整目录片段匹配，可嵌在任务目录下。`files` 按完整文件名匹配。改写过的包装脚本应留作未映射文件。同路径的所有不同副本都参与比较。映射冲突、异常路径、校验失败会中止重建。
- 本地 Git 范围为 `git rev-list --all HEAD` 可见的提交。忽略工作树和替换对象，不拉取远端。缺失的分支、浅克隆及未提交修改会限制结论。每次重建会枚举各提交的文件树，适合按需核对选定的小型代码库。
- 结果只读取 `delivery/relax_mc/*_output/results.zip` 中经清单校验的 `result_summary.json`，按 `bundle_id`、`plan_checksum`、`config_version`、`model_version` 四项关联同项目同轮次的批次。`evidence/verified_results/**/submission_receipt.json` 只采纳 `jobs` 中状态为 `submitted` 的作业，并核对 `archive_sha256`。未匹配的回执可按作业号反查。暂存目录的 `.hpc-*.jsonl` 两条事件只能作为目录线索。
- 新计算应在准备时保留仓库完整提交号、未提交差异和最终输入包哈希。提交时让回执记录项目、集群、作业号和同一哈希。运行时保留实际加载模块路径、源码哈希及输出位置。这里的读取器不修改提交或运行流程。
