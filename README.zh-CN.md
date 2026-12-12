# Scientific Research Agent · 科研记录助手

[English](README.md) · [助手指令](SKILL.md) · [示例库](examples/demo-vault/projects/README.md) · [MIT 许可](LICENSE)

用 Obsidian 保存项目进展。换一个对话或助手时，先读一页项目总览，需要依据再查数据和日志。

**试着问一句**「B 组数据更高，为什么还没选它？分析工具改了什么？」

[电池研究](examples/demo-vault/projects/Research/BatteryResearch/Overview.md)记录 B3 缺测，暂缓比较。[材料工具](examples/demo-vault/projects/Other/MaterialsToolkit/Overview.md)记录缺失值和真实零值的处理方式。两个项目可以追溯到[同一段对话](examples/demo-vault/projects/Conversation.md)。

## 先体验

在 Obsidian 里将 `examples/demo-vault` 作为库打开，从 `projects/README.md` 进入。所有示例均为虚构。如果助手可以访问本地文件，也可以直接发送下面这段话。

> 读 SKILL.md 和 examples/demo-vault/projects/README.md，接着做电池研究。说清楚最新决策、依据和下一步。先只读。

可选命令使用 Python 3.11+ 标准库。在仓库根目录运行，只读示例笔记。

```sh
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --check
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --project Battery --section "当前进展"
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --project Toolkit
```

应能识别两个项目。电池研究中 A 组平均为 92%（3/3），B 组为 93%（2/3）。材料工具说明了为什么要保留数值为零的观测。需要追溯时再打开[当日日志](examples/demo-vault/projects/Research/BatteryResearch/logs/2026-06-18.md)。

## 用 Codex 接入现有库

工具仓库放在私人库外。用 Python 3.11+ 在仓库根目录运行，下面假设 `../notes` 是已有的 Obsidian 库。把路径替换成自己的库根。第一条只预演，第二条完成绑定，第三条只读检查。

```sh
python -X utf8 -B install.py --vault "../notes" --record auto --dry-run
python -X utf8 -B install.py --vault "../notes" --record auto
python -X utf8 -B install.py --check
```

| 库的现状 | 安装器会做什么 |
| --- | --- |
| 已有项目表 | 复用私有配置或 `projects/README.md`。检查别名与路径，只补缺少的配置。其他顶层目录可指定 `--projects-dir Lab`。 |
| 空库或只有 `.obsidian` | 只在库里建 `projects/README.md` 空表和 `scientific-research-agent/config.local.toml`。首个项目确认后再建目录。 |
| 有笔记，找不到项目表 | 只绑定位置，保留只读。显示 `unindexed`，不会把普通笔记当项目。找到正确首页后重跑安装。 |

首次省略 `--record` 时只按要求记录。`auto` 会在生效的 Codex 全局指令中加入一小段提示。开启新会话后，助手在任务完成时判断，已登记项目的可验证新事实自动记，研究判断、方案变更或归属不清先问。查询、只读、暂不记录或没变化时跳过。写后复读，成功只报一行。它依赖客户端加载指令并允许写入，没有后台服务，也不会自动遍历历史。

安装器复用现有入口，首次安装默认放在 `~/.agents/skills`。项目接入和[科研记录](SKILL.md)共用本仓库，个人路径和进度只留在本机。重复运行保留现有模式，`python -X utf8 -B install.py --record manual` 可撤下这段自动提示。`--check` 对入口变化、失效链接或未识别的项目表返回非零状态。切换助手时，直接提供同一份规则与项目首页。

## 让助手认识你的项目

保留原有分类。新建时可把研究放在 `Research/`，工具和测试放在 `Other/`。同一组材料直接并列，组首页只列入口和共用方法。总览可选 `type: research` 或 `type: toolkit`，助手只在归属明确时维护 `workspaces` 路径列表。在哪个目录运行只是线索，成果归属优先。

按任务选读可选的 `skills/README.md`，复用个人技能原件。接续进度和记日志时跳过。首次接入先只读看一项已知进展。写入时使用绑定到目标库的 Obsidian 工具，没有权限时只返回建议段落。

把下面的最小示例放在 `notes/projects/README.md`。表格里的双链使用从库根起算的路径，别名分隔符写成 `\|`。

```markdown
# 科研项目

| 项目 | 也可以叫 | 用途 |
| --- | --- | --- |
| [[projects/Research/Film/Overview\|薄膜测试]] | Film、膜厚测试 | 比较两批样品 |
```

在 `notes/projects/Research/Film/Overview.md` 写下已知进展。保留下面的二级标题，就可以按章节直接读取。

```markdown
# 薄膜测试

比较两批样品的薄膜厚度。

## 当前进展

2026-06-18 第一批测完，第二批只有两次读数。暂时沿用原工艺。
补齐第二批的重复测量后，再按相同口径比较。
```

如果 `notes` 和工具仓库并列，在工具仓库根目录运行以下命令。

```sh
python -X utf8 -B scripts/project_context.py ../notes/projects --check
python -X utf8 -B scripts/project_context.py ../notes/projects --project Film
python -X utf8 -B scripts/project_context.py ../notes/projects --project Film --section "当前进展"
```

`--check` 检查首页别名和总览路径。项目名精确匹配，英文不区分大小写，NaCoO₂ 和 NaCoO2 等价。默认最多返回 1,600 个字符。长文用 `--outline` 看目录、`--section` 选段、`--from-line` 续读，单次扩大范围用 `--max-chars`。脚本不会自动跟随正文链接。

## 在新对话里接入项目

安装后，在对话里调用 [Project Connect](skills/project-connect/SKILL.md)。

- `$project-connect Film` 用项目名或别名直接接入，优先于当前目录。
- `$project-connect Battery, Toolkit` 一次接入示例库的电池研究和材料工具。第一个项目是本轮重点，其余用作参考。重复别名只读取一次。
- `$project-connect` 识别当前工作目录或项目笔记目录。没有唯一匹配时，助手会列出选项。
- `$project-connect --menu` 随时打开项目菜单。菜单按项目首页里的顶层目录分组，只读取登记名称和分类。

在选择框中点选项目，或回复名称或当次菜单编号。多选时可直接回复 `1,2`。全部名称匹配后才替换本次对话的接入范围。取消或匹配失败时保留原范围。

所有项目的接入摘要合计最多 800 字符。优先保留总览路径、简短用途、索引和工作目录。资料入口相对各自总览，关联链接相对项目首页。接入时不打开索引正文、历史对话或日志。任务明确后再读相关章节。接入次序仅影响阅读，成果按实际归属分别记录。

```sh
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --project Film
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --menu
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --project Battery --project Toolkit
```

总览开头用一段话说明项目能做什么。现状、决定、依据和下一步放在前面。需要保留较长历史时，在详细资料之前单独放一行 `<!-- more -->`。普通读取停在这里，指定章节和目录仍可查看全文。项目首页的登记行要放在分界前。

### 让路径辅助判断归属

在总览属性中按需增加 `workspaces`，一行一个完整、稳定的本地目录。下面的路径仅表示格式，需替换成实际存在的目录。Windows 建议用正斜杠。

```yaml
type: research
workspaces:
  - "/work/film"
```

`--workspace` 按目录边界选择最具体的匹配。共享父目录、临时目录和别的项目在用的工具无需登记。某个工作盘离线时，其他项目仍可接入。`install.py --check` 会提示失效的工作路径或缺少的 `.obsidian` 目录。换机器后可先用别名读取，再用 `project_context.py --config ... --check` 严格检查所有工作目录。

### 记录已核实的本地成果

助手先确认事实、日期与成果归属。已登记工作目录中的文件可以用 [record_task.py](scripts/record_task.py) 预演。用实际路径、日期和已经核实的事实替换示例。

```sh
python -X utf8 -B scripts/record_task.py --config ../notes/scientific-research-agent/config.local.toml --project Film --date 2026-06-18 --artifact "/work/film/r2/output.csv" --title "第二次测量" --fact "核对过两条读数。"
```

默认只预演。授权后追加 `--write` 并复读。沿用项目现有的 `日志`、`log` 或 `logs`。首次写入时，项目名或总览文件名含汉字就建 `日志`，否则建 `logs`。多个目录冲突时停止。

按项目、日期、文件和批次识别重复。独立运行用 `--run` 标明批次，避免相同描述被误合并。脚本检查文件存在和目录归属，内容与结论由助手核实。当前任务不移动历史进度。其他来源沿用 Obsidian 写入流程。跨项目经验先提议，批准后再补入个人技能。

### 不同窗口如何接续同一任务

按项目、交付目标和批次判断。提交、完成和验证属于不同进展。任务结束以原始目标已经达成为准，换窗口或一句“继续”不会关闭任务。

助手只在需要查重时查一次候选。下面的命令只返回主题文件名和指定日期的任务位置，最多 600 字符。多个检索词都需命中。省略日期时只看主题文件名，省略检索词时列出候选。

```sh
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --project Film --lookup "薄膜" --date 2026-06-18
```

标题相似只提供线索。再用文件、作业、版本或明确的上下文核实。重复事实跳过，新证据补到原事实。同一天同一任务的新阶段，给 `record_task.py` 加 `--append-to "原任务标题"`，用 `--title` 指定阶段名。脚本只向唯一、有来源的二级标题下追加三级标题，保留前序事实。跨天链接前一天任务并只写变化，独立批次分开记。并发冲突时先重读目标段落。

### 一个问题保留一篇主题

只有以后值得按问题单独查找，且总览或现有索引无法简明承载的内容，才从日志整理成主题。用户明确要求整理时直接按要求处理。讨论次数和长度不作为门槛。

| 示例 | 归档位置 |
| --- | --- |
| 测完两组样品，得到新文件 | 当日日志和数据索引 |
| 为什么两组薄膜需要按温度分开比较 | 如果影响后续分析，整理到“薄膜分组依据” |
| 新证据推翻原来的温度分组方案 | 经确认后更新原主题，保留变更日期、原因及旧证据 |
| 如何校准厚度测量仪 | 有独立用途时另建主题 |
| 论文图 1 的叙事顺序 | 优先放入对应论文或图的笔记 |

先在原有 `主题/` 或 `topics/` 中查文件名，必要时只读最相关的一篇。按问题和适用范围判断。匹配时只写变化，拿不准时保留日志，避免误合并。正文优先展示当前答案、适用条件，再列关键转折和证据双链。来源使用从库根开始的路径和稳定任务标题。研究判断和方案变化仍需批准。

## 日常怎么说

| 你的要求 | 助手的处理方式 |
| --- | --- |
| 「继续薄膜测试。」 | 先读项目首页和目标总览，必要时再读一条依据。 |
| 「记下刚才的任务。」 | 更新有变化的结论，记录日期与来源。数据和代码保留原位置。 |
| 「这个方案为什么改过？」 | 按需读相关日志，保留当时的条件和决定。 |
| 「这段对话涉及两个项目，分别整理。」 | 通用代码与测试归工具项目，研究参数、结果与取舍归具体课题。 |

资料多到不易查找时，再增加数据索引或功能页。换助手只需给它同一份项目首页。换电脑时保留库内相对位置，并重新连接外部文件。

## 可选的 Codex 历史归档

[归档流程](examples/codex-workflow.md)只处理指定的本机、未压缩 Codex JSONL 会话。助手判断归属、提炼内容并生成草稿。脚本检查后直接写入目标库的日志。总览、主题和索引仍由助手更新。

- 仅在安装器尚未创建配置时，将 [config.example.toml](config.example.toml) 复制到仓库外的 `notes/scientific-research-agent/config.local.toml`。相对路径从配置文件所在目录解析，时区决定日志日期。
- 用 `preview` 读取下一轮，再用 `archive --dry-run` 预演草稿，查看会新增、修改和跳过哪些日志。预演不会创建日志、锁或进度文件。需要正式归档时，对同一草稿执行 `archive`。
- 标准目录下会同时查找 `sessions` 和 `archived_sessions` 中指定的会话。移动后核对文件名、会话 ID 和已处理内容的校验值。遇到重复副本或内容变化会停止。
- 旧日志只引用会话时，助手逐轮核对批次、结果和适用范围。已有内容可用 [`covered_by`](examples/codex-workflow.md#a-daily-note-that-cites-only-the-session) 校验原段落及每次回复中的两项证据，保留日志原文。只对确认覆盖的范围推进进度。
- 每批首次预览合计最多 4,000 个消息正文字符，元数据另计。先折叠连续重复行和代码块，仍超长时返回带位置的片段。助手用 `--excerpt 消息ID 起点 终点` 补读，位置从 0 开始，含起点、不含终点。关键讨论不明时继续补读。助手检查后才填写草稿的 `reviewed`，无需用户逐段确认。原始会话和进度仍按完整轮次校验。
- 已配置 `vault_root` 的库需在项目首页登记总览，归档只接受对应项目的日志目录。未配置该项的旧版路径模式保持兼容。中断重试时保留原目标、来源、标题和正文。
- 原始对话、草稿、本机配置和处理进度都应放在私人目录。换电脑时保留原会话和处理进度。其他助手仅凭 Markdown 就能继续项目。

区域时区依赖系统时区数据库或 Python 环境中的 `tzdata`。明确使用 `UTC` 时无需时区库。请按课题实际使用的日期选择时区。

## 开发验证

```sh
python -X utf8 -B -m unittest discover -s tests
```

测试在临时目录使用合成记录，并只读仓库自带的示例。无需提供真实笔记、聊天记录或密钥。
