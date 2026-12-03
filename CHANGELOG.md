# 变更记录

## 未发版（2026-12-03）· 正本对齐：判据索引、用量账、分段自检

- **本批是「正本 → 公开镜像」的一次人工快照搬运**（两仓无共同祖先，按语义逐件搬，不整片覆盖）。
  上游 #20–#26 已在接收侧合入；本批搬的是回搬之后正本侧的定稿：`pr_gate.py` 重写、
  `crew.py`／`patrol.py` 的依赖等待、`selftest.py` 的分段与整支用例面。
- **新增工具**：`card_lint.py`（写卡四体检纯函数，`aurora.py` 直接引用）、`card_upgrade.py`
  （开航时只升当前这张卡）、`usage_ledger.py`（用量账）、`fake_model.py`（确定性假实现器）、
  `selftest_parallel.py`（并行段自检拆件）。
- **新增文档**：`references/channel-fault.md`（通道故障≠实现失败）、`card-guard.md`（卡面判据）、
  `exit-codes.md`、`handoff.md`、`improve.md`、`selftest-segments.md`、`usage-ledger.md`、
  `view-address.md`、`voice-layer.md`；`references/card-fields.md`、`crew.md`、`pr-gate.md` 等同步定稿。
- **公开面收口**：型号名、内部评审通道与内部项目名改成通用说法（外部评审通道／外部实现通道／
  评审 CLI）；`card_upgrade.py` 的默认根目录从写死路径改成当前工作目录。
- **未纳入镜像**：一次性内部迁移脚本（`card_stamp`／`card_sync`／`card_supersede_p2`／
  `card_mixed_migrate`）只在正本使用，不上公开面。
- **自检**：本仓 `scripts/selftest.py` 全量跑过（结果见提交正文）。

## 未发版 · 宿主席分段共享自检夹具

- 宿主和并行段共用隔离的收卡库与船长夹具。单独选中宿主段时也会创建这些夹具，
  两段原有断言各自执行。
- 单独选中 `crew` 段时，技能连锁自检也会先初始化隔离的船员配置。

## 未发版（2026-12-02）· 身份闸：新面孔判人签，未登记的联署直接拦

> 起因：Contributors 里反复出现陌生账号，清理三次都「删了又回来」。根因是清理只扫工作树，
> 而 GitHub 只看提交邮箱与 `Co-authored-by` 联署两处——历史不改就等于没删。

- **`scan_identities()`**：取比较范围内的作者／提交者／联署。未登记的**作者或提交者**判 `HUMAN`
  （新贡献者照样能进闸，只是要人签一次）；**未登记的联署直接 `BLOCK`**——外部贡献者自己提交，
  「人提交、机器挂联署」没有正当场景，而那是陌生账号混进 Contributors 的唯一口子。
- **`pr_gate.py trust --email <邮箱>`**：人签后登记进白名单，只改 `pr-policy.json`，
  ⛔ 不碰历史、不改署名；`pr-policy.json` 本身加进人签前缀——改策略要人过，提交者不能自己放行自己。
- **自检**：pr_gate 增 21–23（新面孔判人签、未登记联署拦、登记后放行），H 批加第 ④ 例
  （白名单在位且策略属人签）。pr_gate 23/23。

## 未发版（2026-12-02）· 外部 PR 准入闸：三档裁决 + 五道闸 + 人签分离

- **`scripts/pr_gate.py`**（新）：外部 PR 的准入判据只住这一处，本地 `review` 与 CI `check` 共用。
  三档裁决——`PASS` 进合并队列／`HUMAN` 只做人工签／`BLOCK` 退回；五道闸——合入（真合一遍，
  读索引 diff，⛔ 不看工作树以免漏掉未暂存改动）、路径（允许前缀／人签前缀）、体量（文件数／
  行数／单文件行数）、编译与 CLI 契约（`py_compile`＋`--help` 冒烟）、公开面（新增行里的本机
  路径与凭据形状，占位路径不误杀）。堆叠 PR 支持按序试合，末态全量绿才把按序 `PASS` 升 `full` 档。
- **`pr-policy.json`**（新）：允许／人签前缀、体量上限、`squash`、不代删 fork 分支。自检脚本与
  `.github/` 列人签前缀——改门槛的人不得让机判放行自己。
- **`.github/workflows/pr-gate.yml`**（新）：CI 只跑 `scripts/pr_gate.py check`，不复制第二份标准。
- **自检**：H 批 3 例——闸自带反向用例全绿、策略在位且人签前缀覆盖门槛文件、CI 只调同一判据。

## 未发版（2026-12-02）· 自检汇总口径合并：归因按记录、计数不再二次扣减

> 同日两条外部修复（#18）与上游的记录制归因各修了一半，这一版把两半合成一套口径。
> 独立复审（外部模型只读评审）指出 ①② 只数条数、标签写错也会绿，补了 ⑥ 反向臂。

- **`scripts/selftest.py`**：
  - `SKIPPED_RECORDS`／`INCONCLUSIVE_RECORDS` 记 `(用例名, 变体)`，不可覆盖；skip／inconclusive
    归集不再读 `TEST_VARIANTS` 字典——同名用例只留最后一次写入，full 段的 skip 会被记到 sparse
    （实况：full=705/704，跳过数 > 未通过数 ⇒ 判 INCONCLUSIVE）。
  - 抽出 `variant_ledgers()`：`total`／`passed` 是 full 段计数器，sparse 循环只加 `sparse_*`，
    **⛔ 归集时不再减一次 sparse**；旧写法把 sparse 段整段少计（SUMMARY 725/725，真值 736/736）。
  - 补计 `capacity ps tolerates non-UTF-8 command lines`（原先只断言、不进 total／passed）。
  - 自检新增变体归集 ①②③④⑤⑥：记录不丢不重、跳过数不超未通过数、两段之和等于真值、
    full 原始计数不减 sparse、同名各归各段、真跳两次同名跨段时标签各记各的。

## 未发版（2026-12-02）· 命名细节下架

- **`references/naming.md` 撤下**：外部读者不需要读音钉死、落选名与诚实缺口的全本；README 增一段「命名」简述（中文槽／拉丁槽／合写与机器名），`SKILL.md` 的指向改到该段。
- 考据细节不再随仓发布。

## 1.35.3-beta — 2026-12-02（执行器名也中性化：不再出现具体 CLI 的名字）

> 上一版把端点与凭据搬出源码，但执行器名还留在代码与文档里。这一版把它也泛化：
> 仓里只讲「快照型执行器／快照通道」（回执是一整包 JSON、跑完才吐），具体是谁由本机配置决定。

- **`aurora.py`**：新增 `_command_kind()`／`_is_snapshot()`——按命令首个 token 查本机执行器表拿 `kind`，
  替掉原先「正则认具体可执行名」的三处判定（静默杀、停滞杀、环境变量注入）。
  环境变量改名 `AURORA_SNAPSHOT_SILENCE_KILL`／`AURORA_SNAPSHOT_IDLE_KILL_MS`／`AURORA_SNAPSHOT_PATCH_DEBUG`。
- **空转补丁脚本更名为 `scripts/snapshot_idle_patch.mjs`**：匹配目标改为环境变量
  `AURORA_SNAPSHOT_MODULE`（缺省 `/runtime.mjs`），不再写死模块名。
- **`review_bridge.py`**：`ask_snapshot`（原按厂商命名）、执行器名取 `channels.exe_of_kind("json_snapshot")`、
  provider id 为 `snapshot`、`root_cause` 前缀 `snapshot_*`。
- **`crew.py`**：评审能力探测读本机执行器的 `capability`（`flag`／`allow`／`deny`），没声明就按本地脚本放行；
  命令拼装读 `channels.cli_spec()["command_template"]`（缺省 `<exe> run "{task}" --model {model} --mode {mode} --json`）。
- **`runtime_policy.py`／`pack.py`／`check_delivery.py`**：工具运行时目录改为 `channels.tool_dirs()`，
  缺省 `.claude/.cursor/.idea/.vscode`。
- **文档**：`references/` 三篇与 `CHANGELOG` 里的执行器名统一改为「快照型执行器／快照通道」。
- **自检**：夹具改用中性执行器 `sx`；修了两处计数口径（跳过项未计入总数、循环用例误用同名变量）
  与一处 provider 取值；全量 **707/707 rc=0**。

## 1.35.2-beta — 2026-12-01（引擎级中性化：通道只留中性 id，真实取值落本机）

> 这一版把「我用哪家通道、走哪个端口、key 放哪、解释器在哪」这类**环境事实**从源码里搬了出去。
> clone 下来的人读到的是机制，不是别人的机器。⛔ 行为不变：老 crew.json 靠别名兼容。

- **新增 `scripts/channels.py`**：中性通道目录。代码只认 `ide`／`gui`／`gui2`／`cli` 四个 id，
  端点、身份文件与字段路径、密钥变量、CLI 解释器与脚本、模型前缀、relay 端点、执行器回执形状
  一律读 `~/.aurora/channels.json`；缺配置就明说「没配」，⛔ 不拿缺省值冒充可用。
  配置目录可用 `AURORA_CHANNELS_HOME` 覆盖（自检隔离用）。
- **`crew.py`**：执行器判定改为「本仓三种壳（GUI 席／评审桥／relay）→ 本机执行器表 → 豆包 CLI」；
  落地判定按四种回执形状（`json_snapshot`／`json_cli`／`plain`／`marked`）分别读；
  CLI 席探活配方取自配置；档位词改为「通用档位词 ∪ 本机执行器的 `tiers`」。
- **`review_bridge.py`**：端点与身份头全走 `channels`（删掉两个厂商专用的取 token 函数）；
  CLI 请求配方读配置；`--provider` 由 `channels.channel_ids()` 生成，⛔ 源码里不再有厂商名单。
- **`gui_seat.py`／`relay_sailor.py`／`crew_harness.py`**：席名、档位、端点、模型清单探针全部配置驱动；
  `relay_sailor` 不再写死端口与模型。
- **零散标识清理**：`aurora.py`／`aurora_view.py`／`check_lite.py`／`crew_resolve.py`／`check_delivery.py`
  的注释、提示语、外发指纹表里不再出现厂商名与档位代号。
- **自检夹具化**：`selftest.py` 注入临时通道夹具（`hx` 结构化流／`hy` 纯正文／`hz` 标记型），
  断言改按夹具口径，本机不再依赖作者那份配置；本版自检 708/708 通过。

## 1.35.1-beta — 2026-12-01（公开镜像：beta 声明、封面与脱敏收口）

> beta 续标：公开这一版是为了「先能用」，不是为了「已稳定」。已知缺陷照旧写在 README 顶部。

- **beta 声明上台面**：README／README.en 标题下直书「beta｜1.35.0-beta｜有已知缺陷，勿当稳定版用」，
  并点名三类未收敛处（稀疏检出、评审通道降级、同机多趟夜航的抢占判定）。
- **封面**：`assets/cover.jpg`（铜版夜航图，客轮「民主」号），README／README.en 标题下按 720px 排版。
- **脱敏收口（公开树）**：清掉全部 `/Users/<名>/…` 主路径、云盘品牌名与内部库名；自检与夹具改为
  「从本仓现推库根／临时造夹具」，clone 下来不再因别人机器上的路径而红。
- **评审通道端点不再写死**：`review_bridge.py` 的 `ENDPOINTS` 改三级取值（环境变量 `AURORA_<通道>_ENDPOINT`
  ＞ `~/.aurora/channels.json` ＞ 缺省），⛔ 源码里不再出现厂商域名。
- **判据卷随索引一起公开**：`judgments/` 30 卷与 `references/judgments.md` 同步（`gen_index.py --check` 通过），
  `tests/` 夹具一并公开，克隆后 `python3 scripts/selftest.py` 可自证。
- **自检夹具去个人化**：`is_self_edit`／越界扫描用例改按 `SKILL_DIR_NAME` 与临时小仓现推，改名成 `aurora` 的镜像仓也绿。

## 未发版｜2026-12-01 移动端「滑一下左栏就长高」：三层一起收口

- **现场**（用户两图连报）：「手指滑动页面右侧时，极大概率触发左侧容器的高度变化」；补一句「整个页面都被上下滑动，理应除了左侧的部分容器之外，整个画面都是固定的」。
- **三层根因**（都是同一件事的三段，缺一层就漏）：
  ① **文档层可滚**：桌面这一档 body 带 padding + `min-height:100vh`，而 `#stage` 是 fixed 不占流 ⇒ body 比视口高一截，整页能被拖走；一滚 iOS 就收工具栏。
  ② **`--stage-h` 跟着工具条伸缩**：`visualViewport` 的 `scroll`／`resize` 连发，把它写成新的可视高度，`#ui` 的 `1fr` 行重算，左栏高度直接跳。
  ③ **间距与字号吃 vmin**：`#ui{padding:3vmin;gap:1.8vmin}`、`--fs:1.55vmin` 都跟「宽高中的小者」走；视口一矮就缩，顶栏两条（em 定高）跟着矮，`1fr` 行把差额全给左栏——实测视口矮 44px，左栏反而长 4px，正好是两道 em 的高差。
- **改法**：
  ① 桌面档 `html,body{height:100%;overflow:hidden;overscroll-behavior:none}`（窄屏分支 stage 是 static，页面必须能滚，不收）；
  ② `makePanGuard()`：宽度没变且高度变化 <150px ⇒ 判为工具条伸缩，`resizeSettled` 与 `syncStageH` 各拦一次（两份独立 last，共用会让后判的认成真变化）；⛔ 删掉 `visualViewport` 的 `scroll` 监听——滚动只改偏移，不改可见区高度；
  ③ 桌面档间距与字号改 vw：`clamp(12px,2.1vw,28px)`／`clamp(10px,1.26vw,18px)`／`--fs:clamp(11px,1.08vw,15px)`，按 1194 宽回算，与旧值差 <0.1px；
  ④ 内滚容器 `#log,#stream,#side{overscroll-behavior:contain}`——滚到底继续拖，iOS 会把剩下的滑动交给文档，文档哪怕 `overflow:hidden` 仍会整页橡皮筋回弹。
- **取证**（CDP，1194×834、touch=5）：改后 `scrollHeight = clientHeight = 834`、`overflow hidden/hidden`；同宽 −44px 后 `--stage-h` 仍 `834px`、左栏 684→685（1px 亚像素）；转屏到 844×390 后 `--stage-h` 正确变 `390px`（该变的照变）。
- **未动**：窄屏分支（单列流淌，本来就要能滚）、#side 内滚、船卡与顶栏结构。
- **验收**：`selftest_view` 77 例全绿（新增 `test_stage_height_ignores_toolbar_shrink`、`test_page_layer_does_not_scroll` 两条静态闸）；8870 已重启。

## 1.35.0-beta — 2026-12-01（停航簿、排队档位、航道临界不跳档）

> beta：这一版是把「开航纪律」补进引擎的那一批，先在自用机器上打标验证，⛔ 不当稳定版用。

- **临时停航 `hold`**：新增 `.aurora/hold.json` 与 `aurora hold` 子命令，作用域 `skill:<名>`／`task:<id>`，
  可带 `--until-hours` 到点自动解禁。`preflight` 命中即出 `sailing_hold` 阻断项。
  ⛔ 只拦 `run`，不拦 `commit`；⛔ 不拿改卡 state 冒充停航。
- **排队档位**：`queue_tier／queue_order`——落点声明里含 `天明渡Aurora` 的卡排 0 档先走，同档按 id 稳定键
  （⛔ 不用时间戳），`preflight` 打一行档位摘要，人读顺序与发船顺序一致。
- **航道临界不跳档**：`LANE_LOAD_CUT=1.5`（核数 1.5 倍以内仍按 2 道，临界区间打印理由）、
  `LANE_ROUND_SLACK=0.45`（1.5 档按 2 档用，不做全局向上取整）、交互降档加底线（≥3 档才让一档），
  修掉 GUI 上航道在 2↔1 之间来回摆的问题。
- **评审桥证据包预算**：固定段超预算七成按比例缩、改动清单必全列、正文三组按需分且每组至少 240 字／份，
  `traversal-ledger-*.jsonl` 不进正文（编号与字段数已由长账索引覆盖），快照通道预算 48k。新增 `--dry-prompt`。
- **宿主席签名**：签字钉内容指纹（run_id／episode 可顺延、指纹对即认），`task_dir` 落不到卡目录时按
  `AURORA_TASK_ID` 上溯；`_rebase_to_worktree` 对 `host_seat.py`／`review_bridge.py` 一律不改写
  ——装置脚本不是被测的树。
- **航道占位不自占**：修掉「1 条航道时 `--resume` 恒 `lane_unavailable`」——引擎在占位前已把本卡推进成
  running／testing，本卡把自己挡在门外。现一律先把本卡从在航集合摘掉再算账，同卡并发仍由单写者锁挡。
- **闸**：selftest 补停航两条（整族命中、`until` 到点解禁）、排队两条、航道临界两条。

## 1.34.11 — 2026-12-01（航次翻页牌右缘不再被切成弧）

- **用户报**（iPhone 报图）：「航次的翻页动画右侧被切除，切成一个弧形（似乎是容器的弧度）」。
- **那道弧是谁的**：不是 `#strip` 的胶囊边，是 `.seg.ident` 自己的。基类给它 `border-radius:999px`，
  窄屏又加了 `overflow:hidden` ⇒ 「执航／航次」这一串成了一个自带圆角裁切的容器；
  它的宽度又恒等于内容宽（`flex:0 1 auto`，没人抢空间时不撑满），右缘正好压在弧上。
  实测：最后一张航次牌右缘 321，ident 右缘 321，严丝合缝——弧就把牌的右角削了。
- **改法**：ident 只是这一串的包，不是视觉容器（胶囊是 `#strip`），⛔ 不该裁东西。
  窄屏把它的圆角退回 0（裁切只剩竖直边），尾部再让出与条高一半等量（`calc(var(--bar-h)/2)`）的内边距，
  牌整张落在弧内。改后实测 ident 右缘 340、末牌右缘 321，留 19px 余量。
- **闸**：`test_mobile_voyage_flap_not_shaved_by_ident_arc`。

## 未发布 — 2026-12-01（荧屏钮收成「荧」、关态并入「待命」胶囊，1.34.10）

- **用户令**：「『荧屏』缩略为『荧』」；「荧屏 off 的时候，按钮风格应该同『待命』的」。
- **为什么之前不像**：「待命」那枚胶囊（`#banner` 无状态类）的形是**它自己的两个伪元素**给的——
  `::before` 顶部高光面、`::after` 锥形亮边（`conic-gradient` + mask 挖空），再叠一层
  `inset 0 1px 0 rgba(255,255,255,.50)`、`inset 0 -2px 0 rgba(0,0,0,.45)`、`0 8px 20px rgba(0,0,0,.45)`。
  荧屏钮只有 `.card` 的玻璃底加一圈 `--cardhalo` 外晕，于是并排时一个硬边亮牌、一个散光软块，不像同一家。
- **改法**：关态（`[aria-pressed="false"]`）把那三样原样重画一份，并把 `--cardhalo` 掐成 0 —— ⛔ 不给它散光，
  散光一开就又不是「待命」了。开态（蓝填 + 荧光）不动，仍是这一颗钮的「点亮」。
- **闸**：`test_crt_button_off_wears_pending_banner_bone`（关态锥形边 + 高光面 + 外晕归零、标签为「荧」）。

## 未发布 — 2026-12-01（竖版：荧屏提到标题行右侧、转屏后背景不再拉伸，1.34.9）

- **用户令**：「竖版情况下，荧屏应该和标题同行，且画面靠右」。
- **原来为什么不在**：竖版没有桌面那条 `banner | strip` 双列，`#crt-toggle` 是 `#strip-wrap` 的第一个子元素，
  于是它跟着执航条落在第二行最右——离标题隔着一整条告警区，读起来像执航条的附件。
- **改法**：竖版把荧屏从顶栏流里提出来，`position:absolute;top:12px;right:12px` 钉在 `#ui` 右上角，
  与标题同顶；宽度对齐不靠 `height`（em 按元素自身字号算，.86em 与 1.05em 差出一截，上一版实测 36.2 vs 44.1），
  而是把盒模型抄全：`font-size:1.05em;line-height:1.5;padding:.55em 1em;border:1px solid transparent`——
  字号、行高、竖向内边距、描边一致，高度自然一致（实测 42.3 / 41.5，差 0.8px 属行高取整）。
  标题同步让出右侧缺口 `max-width:calc(100% - 5.6em)`，⛔ 长标题不钻到钮底下。
- **顺带**：荧屏离开后 `#strip-wrap` 只剩执航条，窄屏整条吃满宽度，航次号位置更松。
- **同批第二条（转屏拉伸）**：用户报「来回竖版、横版切换后，背景动效被拉伸（位图肯定被拉伸过）」。
  `#live` 的 canvas 位图尺寸只在 `resize()` 里按 `clientWidth/clientHeight` 重建，而 `resize()` 只挂在 window.resize 上；
  iOS 转屏那一下**常常在布局换完之前**就发一次（甚至量到 0），之后就再不补发 ⇒ 位图停在旧比例，
  CSS 把旧位图拉满新盒子，背景与水面一起被横向抻开。`#still` 是 `contain`，不是它被拉。
  改法：①转屏/可视视口变化后连量三拍（立即、120ms、400ms）；②`loop` 里每 500ms 拿盒子实际尺寸与位图尺寸比一次，
  不一致就重建——⛔ 不把这件事全押在事件上（事件会晚、会丢、会量到转屏前的布局）。
- **闸**：`test_mobile_locks_horizontal_and_keeps_voyage_visible`（荧屏绝对定位＋标题右侧缺口）、
  `test_backdrop_rebuilds_after_rotation`（三拍＋自愈）。
- 桌面分支未动：仍是 `banner | strip` 双列，荧屏在执航条左侧。

## 未发布 — 2026-12-01（手机端：锁横滑、荧屏回位、航次号不再截断，1.34.6）

- **用户令**（两张手机报图）：①「gui 没有锁定左右，导致可以滑动」；②「荧屏显示位置奇怪」；③「航次号被截断」。
- **病根三条**：
  1. 页面级没有横向锁。`#log` 里的长 JSON 行没有断点（`overflow-wrap` 缺省 normal），把流式卡片撑到比视口宽，
     再叠上 `body` 无 `overflow-x` 约束，整页就能被拖着左右晃。
  2. 窄屏顶栏还在 `flex-wrap:wrap`：`#crt-toggle`（荧屏）被挤到第二行独占一行居中，读起来像一颗乱入的胶囊。
  3. 桌面那条 `#strip-wrap{padding-left:clamp(4px,22vw,320px)}` 是为横幅让位留的，窄屏没清掉——402 宽的屏左让 88px，
     剩下 314 装船名＋航次号，「61128VA」正好被右缘吃掉。
- **改法**：①`html,body{max-width:100%;overflow-x:hidden;overscroll-behavior-x:none}`，`#stage`/`#ui` 同步 `max-width:100%`；
  ②`#log{min-width:0}`、`#stream{min-width:0;overflow-wrap:anywhere}`，长 JSON 就地换行；③窄屏 `#strip-wrap` 改 `nowrap`、
  `padding-left:0`，荧屏 `order:2` 钉右侧小钮，`#strip{order:1;flex:1 1 auto;min-width:0;overflow:hidden}`，
  船名牌 `.flap-whole{width:auto}` 按当前名自适应，航次号完整显示。
- **闸**：`test_mobile_locks_horizontal_and_keeps_voyage_visible`（认横向锁、认 nowrap＋零左让、认荧屏 order:2、认长行可断）；71/71 绿。
- 393×852 iframe 实测：`document.scrollWidth == innerWidth`（500 与 1440 两档均等宽），荧屏与船票同行，航次号完整。

## 未发布 — 2026-12-01（手机端：「57 埭」展得开、右缘渐隐，1.34.8）

- **用户令**：①「新 bug：标签栏点按 57 埭，无法正确展开」；②「补个右缘渐隐」。
- **展不开的根因是本轮自己造的**：1.34.7 为了和执航条齐平，把 `#tabrail` 钉成 `height:var(--bar-h)`（40px）。
  展开时 `#tabs` 会换行成好几行，40px 的盒子把第二行以下全裁掉——看着像没展开，其实展开了。
  ⇒ `#tabrail.open{height:auto}`（展开态放开高度，`#tabs` 仍受 `max-height:min(46vh,300px)` 封顶、内部滚），
  收起态保持 40px 与执航条齐平。实测：收起 40.3，展开 302（内容 419，内部滚）。
- **渐隐一直没挂上**：`syncTabOvf` 只在 `renderTabs` 末尾算一次，而那会儿轨道刚 unhidden、字还没量完，
  `scrollWidth-clientWidth` 常是 0 ⇒ `ovf` 类永远加不上，右缘就是一刀切的硬边。
  ⇒ 滚动时、resize 时、渲染后的下一帧、以及 120ms 后再各算一次；滚到底会自动摘掉，⛔ 不做「一溢就永久蒙」。
- **顺手**：窄屏 `#tabs` 常留 `padding-right:3.4em` 给绝对定位的「57 埭」，⛔ 别让标签钻到计数钮底下。
- **荧屏扫描线会「挣脱」**（同日第三条）：「移动端荧屏 on 下扫描线未固定在画面中，可以被滑动」。
  机理 `#crt` 是 `position:absolute;inset:0`：桌面端它挂在 fixed 的 `#stage` 里，正好铺满一屏；
  窄屏 `#stage` 改 static 之后，它改以**文档**为包含块——铺满整篇（实测高 1056、视口 813），跟着内容一起滚。
  ⇒ 窄屏 `#crt{position:fixed;inset:0;height:100%}`，与 `#still`/`#live` 同一层语言。实测滚动 243px 后 top 仍是 0。
- **执航牌宽「全域固定」补完**（同日第四条）：「仍然没有完全修正，执航的翻页动画的宽度是要依照最长船名全域固定的」。
  上一版我在窄屏把它改成了 `width:auto`（为了让航次号不被挤走），等于把「全池最长名定宽」这条令撤了；
  翻动期再临时按「本段动画里出现过的名字」钉 px ⇒ 每次翻的宽都不一样，落定又跳回当前名宽。
  ⇒ 恢复一条口径：牌子宽度**只由全池最长船名决定**（`--vessel-w`，桌面窄屏同读），长度不随当前名、不随动画变；
  ⚠ 量宽挪到「同名不翻」早退**之前**——原先早退那次不量，首屏是 max-content 宽，直到第一次翻动才跳到池宽。
  实测 393/500 宽下：翻动 11 帧全是 140px，落定 140px，格子 61128VA 仍完整。
- **闸**：`test_mobile_rail_expands_and_fades_right_edge`、`test_crt_scanlines_pinned_to_viewport_on_mobile`、
  `test_mobile_bars_match_and_flap_keeps_width`（改认定稿口径：窄屏也读 `--vessel-w`、量宽在早退前）。

## 未发布 — 2026-12-01（手机端：执航牌翻动时宽度、两条顶栏同高，1.34.7）

- **用户令**（iPhone 报图）：①「执航翻页动画进行时宽度错误」；②「标签切换栏的高度异常，理应和上面的执航、航次容器一致」。
- **牌宽为什么塌**：窄屏把 `.flap-card.flap-whole` 放成 `width:auto` 由文字撑，同时又给 `.flap-inline{max-width:100%}`——
  牌成了可缩的 flex item，父级一窄就被压到 `min-width:1.2em`（实测 20px，船名裁成一截）；翻动时更糟：
  `card.innerHTML` 换成四个 `position:absolute` 的半片，没有任何文字再撑宽度，auto 直接塌到底。
  ⇒ 牌改 `flex:0 0 auto`、`.flap-inline` 去掉 `max-width:100%`；窄屏翻动期由 JS 把宽度钉成 px
  （取当前宽与各页文字宽的最大值），落定后 `card.style.width=''` 交回 CSS。⛔ 不再出现「翻到一半牌子缩成一格」。
- **栏高为什么差 14px**：tab 钉 `min-height:44px`（当年为触摸靶），再加 `#tabrail` 上下各 `.3em` ⇒ 54px；执航条只有 40px。
  ⇒ 窄屏定义 `--bar-h:3.02em`（执航条自身内容高），`#strip` 与 `#tabrail` 同读这一条，tab 拉满栏高、上下不再自己撑；
  实测三条（执航条 / 标签栏 / 荧屏钮）高度同为 40.3px。⛔ 别再塞固定 44px。
- **闸**：`test_mobile_bars_match_and_flap_keeps_width`；视图闸 72/72。

## 未发布 — 2026-12-01（状态胶囊的填色荧光，1.34.6）

- **用户令**：「这个 button（#banner「已入港 committed」）内部的填色也能有荧光感吗」。
- **为什么它一直没光**：`text-shadow` 只作用在字上；#banner 是顶栏唯一一块**实心亮色**，字光罩不住它，
  原先只有一道 `0 8px 20px` 的黑投影把它压在背景上，读起来像一张贴纸。
- **改法**：荧屏开着的同一开关下给它两层光——外圈用本状态色 `--state-halo`（四态各一份：
  蓝 .40／绿 .42／橙 .44／灰 .30，比 `--state-soft` 的 .14 实，罩得住亮填色）晕开 16／34px；
  `::before` 那层高光面同时抬亮（.40 → .60）并加内发光，金属牌才有「灯打在表面」的感觉。
- **不动的**：渐变、深色文字、光谱描边、`pop` 动画一律原样——荧光只加在光上，不改对比度。
- **追加用户令**：「57 埭」只保收起态的对齐，展开时位置保持不变。收起态用 `top/bottom` 各钉 .32em 压住一条 tab 的高度；
  展开态改回只钉顶、给第一行高 `1.94em`，并把 `#tabs` 自己新增的 `.2em` 上内边距算进 `top`（实测中心线 108.1 vs 107.9，
  差 0.2px）。⛔ 别再让这个钮跟着轨道高度伸缩。
- **闸**：`test_banner_fill_glows_with_state_hue`（认四态 halo、认两层外晕、认高光面抬亮）；70/70 绿。

## 未发布 — 2026-12-01（跳过实现器的否决只在卡上有 fix_command 时生效，1.34.4）

- 上一版一刀切：`repair_allowed` ＋实质 fail 就不许跳。自检 skipme 用例证明会误伤——那类 fail 由人 `touch` 修复，
  卡上根本没 `fix_command`，拦住等于逼实现器白跑一轮。判据收紧：读运行时 `task.json`，只有声明了 `fix_command` 才否决跳过。
- 本条补记（提交 `0fa81ebd` 当时只升了 VERSION、未写 CHANGELOG）。

## 未发布 — 2026-12-01（证件卡合并、航道卡瘦身、成本词改「未报」，1.34.5）

- **用户令**（「全批」）：①`#head`（卡名／分支）与 `#stats`（轮次／改动／成本）两张卡合一；②成本未知的「未读数」
  与顶栏取件牌「未读 18」撞词，换掉；③「航道」卡里「橙 在航／占位、灰 本机限流、虚线 空闲」图例、
  待航不占点说明、「不是物理 CPU 监控／灰点不指向特定外部进程」、自适应总／本次／窗口明细——用户判为
  「对用户不太有用的信息、不用关心的保护性声明」，要优化。
- **合并做法的理由**：`#head` 答「这张卡是谁」，`#stats` 答「这张卡走到哪」，读者永远连着读，中间却隔一道卡框＋10.92px 缝；
  同页「航道」「航况」都是标题行＋内容一张卡装完。故 stats 并进 `#head`，中间只加一条 1px 内高光线
  `.head-stats`（`border-top`），⛔ 不做卡中卡、⛔ 不动 stats 的三列网格与 `.stat.cost{grid-column:span 2}`。
  无选中航次时 `.head-stats:has(.stats:empty)` 整段隐藏，不留一条空线。
- **成本词**：「未读数」→「未报」（`costValue` 与 `costNote`、检查项 `chip` 的未知态一并改），
  ⛔ 再与取件牌「未读」共用字面。
- **航道卡瘦身**：删 `.lane-legend` 整行与 `.lane-legend` 样式；`lane-note` 只在超载／读数未知时出；
  `patrol-note` 只在异常 >0 时出（无异常整行 `hidden`，旧版常驻「异常 0 项 · 只读；自适应…」读者读不出任何决定）；
  图例语义、待航张数、自适应口径、巡狩只读声明全部下沉到 `#lanes-card` / `#patrol-note` 的 `title`（悬停才出，机器原文不丢）。
- **闸**：`test_patrol_and_adaptive_summary_are_visible` 改名 `..._are_kept_but_quiet`（认「异常才上屏」＋
  ⛔ 再拼回屏上那行）；新增 `test_identity_and_stats_share_one_card`（认合并、认分隔线、⛔ 独立 stats 卡、⛔「未读数」）；
  `test_cost_moves_to_task_card_and_unknown_is_not_zero` 改认「未报」并加反向项。64/64 绿。
- **同批用户令之二（2026-12-01 追加）**：
  ①顶栏「未读 N」胶囊下线——它按了没反应、动态也看不出变化，是个死控件；改成页面载入时一条可关的提示
  （`S.inboxHinted` 保证每页最多一次），未读数仍写进 `document.title`，机器原文在 `/api/state.inbox`。
  ②暖字配冷光：字光 RGB 写死永远冷蓝，琥珀／橙／稻黄的字被冷晕一围就「发蓝」。新增 `--textglow-warm(-sm)`
  暖档，`.ln .m .tag`、`.vline.odd .k`、日志草稿行、`#logmode button.on`、`never` 标记等走暖档；翻字牌暖白另给
  一档暖中性光；`#strip b`／`.vline .k` 改随状态换光（`--state-glow`，四态各一份）。
  ③按钮填色出光：`text-shadow` 只亮笔画，填色得用 `box-shadow`——「荧屏」开态的蓝填与「气象／原文」选中态的琥珀填
  各加一层同色外晕（荧屏-host 只在 `crt-on` 生效，与字光同一个开关关系）。
  ④「协图」从顶栏胶囊降级到日志标题栏，与「气象／原文」同一档（顶栏那个钮比荧屏还醒目，轻度用户用不上）。
  ⑥iPad 独立网页应用（加入主屏）打开时「画面偏上、底部一条黑边」：`black-translucent` + `viewport-fit:cover` 下，
  `position:fixed` 按载入时的 layout viewport 结算，状态栏／home indicator 让出后不再补高。改为 JS 用
  `visualViewport.height` 写 `--stage-h`（转屏／resize／visualViewport resize 都重算），`#stage` 读它；只在桌面分支生效，
  ⛔ 别给窄屏的 static 舞台钉高度。同时 `#ui` 底部让出 `env(safe-area-inset-bottom)`，展开的航次条封顶
  `min(46vh,300px)` 内部滚（57 埭全铺开会吃掉五行）。闸：`test_stage_height_follows_visual_viewport`。
  ⑤`#tabcount` 与左侧 tab 上下不对齐：旧版固定 `top:.32em` + `height:1.6em`，比 tab 矮 6px；改 `top/bottom` 各钉 .32em
  再 flex 居中，实测两者中心线同为 y=105.4。
  闸：新增 `test_inbox_pill_demoted_to_one_time_hint`／`test_coord_button_sits_with_log_mode_toggles`／
  `test_glow_hue_follows_text_hue`／`test_tabcount_straddles_rail_height`，并把「协图在顶栏」的旧断言改成
  「在 #logmode 里、⛔ 回顶栏」。68/68 绿。
- **判据上提**：`references/crt-shader.md` 9.8「侧栏一张卡只装一件事，但不是一件事一张卡」——同一读者的同一眼
  （是谁／走到哪）必须同卡；免责与自证进 `title`，屏上只留有事的告警。

## 未发布 — 2026-12-01（耗时读数挪进「航况」标题行，1.34.3）

- **用户令**：耗时「虽然有用，但不是重点」，从顶栏挪到「航况」标题行靠右，标题靠左，排版照同页「航道」那行
  （`flex` / `align-items:baseline` / `justify-content:space-between`）。
- **改法**：`#elapsed-pill` 从 `#strip-wrap` 移入航况卡；新 `.cond-head` 与 `.lane-head` 共用一条排版规则
  （不复制第二份 flex）；耗时不再当顶栏胶囊卡，降为 `.72em`／`--text-2`／等宽数字，右端与「总·闲·待」那一档同层。
  `title` 原样保留（ledger.jsonl 记的外部命令耗时，不含排队与人工等待）；`id="elapsed"` 未动，JS 零改动。
- **字光**：`#elapsed-pill` 从三层字光名单移进薄档（`.72em` ≈ 10px，三层大晕会糊）。
- **闸**：`selftest_view.py` 的 `test_strip_is_single_line_without_clock` 改断言（认 `.cond-head`、认共用排版、
  ⛔ 不再是顶栏小卡）；63/63 绿。
- **未动**：顶栏其余牌（协图／荧屏／执航／未读）、航况正文、任何只读红线。

## 未发布 — 2026-12-01（弹窗字光按页分档，1.34.2）

- **用户报**：「协图弹窗里的文字辉光有问题，可读性很差；航次报告的弹窗却显示得不错」。同一份注入样式、同一个 `html.tglow`，
  差别在页面自己的排版：报告页单列大字号，三层晕压得住；协图是 12px 密排小字的网格。
- **根因**：`text-shadow` **会继承**，注入样式里的 `html.tglow body{…}` 一铺就是整页每粒字都罩 22px 空气层——
  晕盖到邻行，`--text-3` 的灰字被自己的光洗掉。
- **改法（按页分档，⛔ 不是整页减光）**：`syncFrameGlow()` 给帧内 `documentElement` 写 `data-kind`；
  协图档在注入样式里减到两层 2／6（去掉 22px），标题与指标留 3／9 中档，`.muted .refs .sub .tag .metric small code`
  只留 1.5px 贴笔画；报告页照旧三层，一字未动。
- **判据上提**：`references/crt-shader.md` 新增 9.7（两页对照表＋「密排小字弹窗先问最小字号」的反向判据）。
- **闸**：`selftest_view.py` 新增 1 条（coordination 减档存在、小字名单含 `.muted`／`.refs`、`data-kind` 有写、
  减档规则内不许再出现 22px），63/63 绿；1440 宽两版截图对照过观感。
- **未动**：报告页样式、扫描线／暗角／卡光、`?glow=0` 旁路、任何只读红线。

## 未发布 — 2026-12-01（卡不入库、判据上提，1.34.1）

- **起因**：宿主问「提交卡片有什么意义，它不就是一次性的」。查下来卡的生平（指令、回执、`loop.log`、`evidence`）全在
  `.aurora/tasks/<id>/`，而 `.aurora/` 早已不入 git；卡面单独入库等于**只留指令不留结果**，谁也没法从 git 复核这趟干成了什么。
- **口径**：卡是消耗品，判据才是正本。`cards/` 从 1.34.1 起不进 git（`.gitignore` 排掉，34 个卡面已 `git rm --cached`，
  盘上原样保留、`intake`／`cardcheck` 照旧管）；卡里新立的边界／口径／禁令，收航前抄进 `references/` 对应卷——
  只有那里进 git，也只有那里有演进史。
- **配套**：`references/card-lifecycle.md` 新增第七节（卡不入库、判据上提、血缘怎么查、本卷不做什么）；
  `references/card-fields.md` 新增「写卡六」指向它。
- **提醒**：`land` 的「岸上收工」那行尾巴加一句「判据记得上提 references（卡本身不入库）」；机器判不了哪句是判据，这一条靠人。
- **未动**：状态机、`preflight`／`commit`／`land` 的放行条件、`codes`／`cardcheck` 行为、并行容量、GUI 字段、
  `.aurora/tasks` 的既有内容——一律未碰。卡面文件盘上一个不删。

## 未发布 — 2026-12-01（航次码全库唯一＋卡面状态前置闸＋卡生命周期规约，aurora-guard-p1）

- **两件事故（实读）**：
  ① 宿主把**已入港**的 `mutual-learning-operations-p1`（航次 61128VF，commit 63609853）当成未竟卡去改卡面，
  改完才发现那张卡早就靠岸，改动只能**整件回滚**——白干一轮，且没有任何东西拦那一步。
  ② 同时查出 `mutual-learning-visual-p1` 与它**撞同一个航次码 61128VF**，而 `status` 照常显示、
  没人报错（40 张卡里逐行比对六位码，本来就没人会做）。
- **A. 航次码唯一化**：`voyage_code()` 定序号时**先扫全库已 pin 的码当占用表**，起点号被占就在同一小时桶内
  顺延（A→B→…→Z→AA→AB），找到没被占的号才返回、由 `save_task` 写进 `voyage_code`。
  用户手给的 `voyage_code` 视为权威，原样返回、⛔ 不改写。
  为什么起点号不可靠（本次实测）：`save_task` 用 `os.replace` 原子重写 `task.json`，macOS 上这会**刷新 birthtime**，
  于是老卡在「按建卡时间排序」里排到新卡后面——旧口径只靠这一步，两次建卡各算一次就都拿到 VF。
  拆出 `_voyage_prefix`／`_voyage_seq`／`voyage_code_format_ok`／`voyage_code_prefix_of`／`voyage_taken_codes`。
- **B. 新增 `aurora.py codes`**：列 `code`／`task_id`／`state` 三列（`--json` 另给 `conflicts`／`format_errors`／`ok`
  与每张卡的 `conflict_with`），撞号或格式异常即 **rc=2**，干净 rc=0。
  `codes --fix` 只动 `state=pending` **且** `current_run` 为空的卡，重排写 `voyage_code_prev` 留痕；
  committed／cancelled／任何跑过的卡一律打印 `历史码不改` 且**不写盘**。修完自己复扫一遍再出读数。
- **C. 新增 `aurora.py cardcheck --path <cards/**.md>`**：解析卡 id 后查库——pending 退 **0**、
  非 pending 退 **3** 并输出「已入港，改卡面无效；要改请开 `<id>` 同族 supersede 新卡」、
  缺 id／卡面 JSON 不合法／库里没这张卡退 **4**。`intake` 撞已存在非 pending id 时复述**同一句**
  （`card_locked_message`，两处共用一份文案），⛔ 不再只写「已在库」；`--force` 对它无效。
- **D. 制度文本**：`SKILL.md` 加「改卡前三条」（先 `cardcheck` 查状态／再 `codes` 查撞号／committed 只读、
  改动走 supersede），退出码表补 `codes`／`cardcheck` 的复用口径（⛔ 不新开数字）。
  新增 `references/card-lifecycle.md`：三状态写面表、supersede 命名与三件必做、撞号处置四步
  （发现→`codes --fix`→`codes` 复扫→CHANGELOG 留痕）、新号发放口径、本卷不做什么。
- **E. 迁移复核（本轮宿主已手改，本卡只证明结果）**：`mutual-learning-visual-p1` 61128VF → **61128VI**，
  旧号留在 `voyage_code_prev`；`mutual-learning-operations-p1` 保持 61128VF 不变。
  全库 `aurora codes` 实测 **42 张卡 · 撞号 0 组 · 格式异常 0 张 · rc=0**。
- **实测读数**（临时库，逐条跑过）：
  pin 撞码顺延——同小时两张卡拿到 `61201LA`／`61201LB`，前缀相同、格式合法；
  人为把 B 改成与 A 同号后 `codes` **rc=2** 且两行都标「撞号（与 … 同号）」；
  `codes --fix` 后 committed 那张 `voyage_code` 一字未动、`voyage_code_prev` 未出现，
  pending 那张 `61201LA → 61201LC` 且 `voyage_code_prev=61201LA`，复扫 rc=0；
  `cardcheck` 三态实测 3／0／4，缺 id 与坏 JSON 均 rc=4。
- **回归**：`selftest.py` 新增 6 条用例（pin 撞码顺延／`codes` 三列 rc=0／`codes` 报冲突 rc=2 两种输出／
  `codes --fix` 只动 pending 且留痕／`cardcheck` 三态／`intake` 撞已入港 id 走 supersede 话术且 `--force` 不放行）。
- **未动**：状态机与状态名、`preflight`／`commit`／`land` 的放行条件、并行容量、GUI 采集与展示字段、
  任何已入港卡的历史码、`cards/` 下任何卡面文件——一律未碰。

## 未发布 — 2026-12-01（靠岸通知可信化＋取件口，aurora-notify-p1）

- **病灶（实读）**：`.aurora/notifications.jsonl` **63 条记录有状态、无结果**。`strait_notify` 里
  `osascript` 与 `AURORA_NOTIFY_CMD` 两条通道都被 `except: pass` 包着，失败与成功在账上一模一样。
  于是「弹了没看见」与「根本没弹」无法区分——航次跑完一切正常，界面静默，只有打开 GUI 才知道完成。
- **A. 通知结果入账**：每条记录新增 `notify`（`strong`／`channels[]`／`method`／`rc`／`err`／`ms`）。
  两条通道都试、都记账；`method` 取第一条 `rc=0`，全失败取最后一条并保留其 `rc`／`err`。
  超时记 `124`、命令起不来记 `127`。失败不阻断航次（显示层红线），但往 stderr 打一行
  「提醒未送达（osascript rc=7）：…；航次照常，结果见 aurora inbox」。⛔ 不再静默吞异常。
- **B. 降级取件口**：终态（`ready_to_commit`／`committed`／`stuck`／`failed`／`cancelled`）写
  `.aurora/inbox/<task_id>.json`。幂等三条：不产生第二份、内容更新为最新、`read` 状态保留
  （`first_ts` 也不变）。新增 `aurora inbox`（列未读）与 `aurora inbox --read [--task <id>]`（清读）。
  ⛔ 只写 `.aurora/inbox/`，⛔ 不进 worktree、⛔ 不进正本 diff。
- **C. 阻塞等待**：新增 `aurora wait --task <id> [--timeout 3600] [--interval 5]`。
  已是终态立即返回 0 并打 `状态 X`；超时退 **4**（`EXIT_WAIT_TIMEOUT`）并打当前状态与建议。
  `--interval` 下限 1s（⛔ 忙等）。**只读**：不 build、不 run、不写状态、不建 worktree、不发船。
- **D. GUI 未读兜底**：`/api/state` 新增 `inbox`（`count`／`total`／`tasks`／`latest`）；
  页面 `<title>` 与顶栏牌子显示未读数（「天明渡 · 航海日志 · 1 未读」／「未读 1」），
  未读为 0 时牌子 `hidden`、标题回原样（⛔ 不画一个「0」占位）。靠岸后随现有轮询自动可见。
  ⛔ 不改页面既有信息内容、⛔ 不加前端依赖、⛔ GUI 不替人清读（只读展示层）。
- **E. 开船打印地址**：`run`（含 `--detach`）在视图启动时打印本机与局域网两条地址
  （复用既有 `print_view_links`，每条 URL 独立成行）；`--no-view` 时明确打一行
  「未启动航海日志 GUI（--no-view）」，⛔ 静默略过。`--json` 时不打（stdout 留给机器）。
- **实测**（假 osascript：临时目录里放退 7 的 `osascript` 并前置 PATH）：
  账上 `rc=7`、`err="boom: 通知被拒"`、`method=osascript`、`ms` 为整数——**不是空**；
  stderr 出「提醒未送达」，卡仍正常靠岸 `ready_to_commit`。
  inbox 幂等：同卡二次终态后目录仍只有 `notify.json`，`read` 保持 `true`、`first_ts` 不变、`ts` 前进。
  `wait`：终态卡 0.19s 返回 0；pending 卡 `--timeout 2` 退 4（实测 2.19s，非忙等），
  `task.json` 字节不变、无 worktree、无 `launch.json`。
- **回归**：`selftest.py` 新增 8 条用例（通知失败记账／不阻断航次／取件单列未读／`--read` 后消失／
  幂等＋read 保留／`wait` 终态立即 0／`wait` 超时退 4／`wait` 只读／`--no-view` 提示行）。
- **未动**：状态机与状态名、闸门与放行条件、并行容量与批次、事件 kind 词表、回执字段、
  自动 commit／push——一律未碰。新增文档 `references/notify.md`。

## 未发布 — 2026-12-01（性能开销整治：巡检→评估→优化三相，依据 aurora-perf-p1）

- **巡检（只读）**：新增 `references/perf-baseline.md`（六条主路径冷进程各 7 次取中位＋机器／卡数／体量同批记录）、
  `references/perf-hotspots.md`（7 条热点，每条给 path:line／坏值出生点／复现命令／影响面）、
  `references/perf-map.md`（开销结构一页，按内部判据库结构篇五件套组织）。三件都是**文档，不进裁决语境**。
- **H1 `store_size()` 全树 `rglob` 去重**：一次 `status` 里它被调两次（打占用行 + 判 2 GB 阈值），
  每次都是一整趟全树遍历（本机 12 194 文件、53 080 次 `posix.stat`，占 `status` 九成）。
  加 `_memo` 参数让同一次调用内共用一趟；⛔ 不引入跨进程缓存（那是第二个真值源），进程一退即失效。
  不传 `_memo` 就是老行为。
- **H2 `task.json` 每次 `status` 白读一遍**：`task_label()` 内部又调 `voyage_code()` 去 `read_json`
  同一份 `task.json`，而调用方 `record` 已经就是那份文件。实测 `read_json` 共 80 次／40 个路径，
  40 个路径各读 2 次。改法：`task_label(..., code=None)` 可接收调用方已有的 `voyage_code`，
  不传仍走老路——其余 4 个调用点行为一字不变。
- **实测（同一条命令、交替跑、N=9、取中位、stdout 逐字节比对）**：
  `status` **499.2 ms → 336.6 ms（−32.6%）**；`status --json` 336.0 → 334.0 ms（−0.6%，该分支本就不走这两处）；
  `--version` 与 `preflight` 的 ±3~7% 是同机负载噪声，⛔ 不计入收益。四条命令 rc 与 stdout 全部一致。
- **GUI 动效面**：7 组 `@keyframes` 与全部 CSS transition 逐条核过，**已是 transform／opacity，无布局属性过渡**，
  JS 也无 `style.left/top/width/height` 写入——**这一面无需改动**，如实登记而非硬凑改动。
- **GUI 渲染刷新面（3 处）**：① 标签条按 `id` 增量复用（以前每轮 `tk.innerHTML=''` 拆 27 个再建 82 个，
  现在稳态每轮只建 1 个、拆 0 个，DOM 快照逐字段相同）；② `stats`／`votes`／`evid` 按内容签名短路
  （稳态每轮 3 次无条件子树重建 → 0 次）；③ `paintIdle` 值没变就不写（每秒 1 次空转重绘 → 0 次）。
  ⛔ 信息内容、排序、`aria-*`、`title`、刷新时效（仍每轮轮询）全部不变；⛔ 不动观感时长／缓动／触发时机。
- **selftest 耗时归因**：整轮约 439 s，七成归因到 **`run()` 每次调用都起一个完整新进程**
  （163 处调用点 × 270.6 ms 起停，加命令自身耗时）；声明式等待 21 处合计 20.8 s、真 git 操作 55 处。
  后两者是正确性成本，⛔ 不删不改假夹具。**本卡不动 selftest.py 架构**（判档：不值得修，风险大于收益且触 forbidden）。
- **回归闸**：`selftest.py` 改前改后各跑一遍完整套件，两棵树均 **CORE 680/683、full 673/676、sparse 7/7**；
  3 条 FAIL（`host signature survives waiting-to-resume…`／`ordinary same-episode resume…`／
  `resume plan preserves logical identity…`）在两棵树上**一字不差**，属前人未登记的漏网，**不是本轮回归**。
  `selftest_view.py` 62/62。
- **体量**：`SKILL.md` 546 → **500 行**（GUI 只读航海日志一节下沉 `references/dx.md`，
  诚实缺口一节下沉 `references/honest-gaps.md`；⛔ 只搬位置不删判据，逐行核对零丢失）。
- **未动**：命令行入口与参数、退出码三态、`--json` 键集与语义、事件 kind 词表、回执字段、
  语气层字数上限、脏保护 D3、evidence 保护、评审与票决机制——一律未碰。

## 未发布 — 2026-12-01（改进回路与统一评审事实模型，1.34.0）

- **纯决策内核**：新增 `review_policy.py`，把实质 verdict、通道、契约、身份与证据五维分开归一；`judgment_valid` 与证据新鲜度分离，`review_failure` 只保留真实实质 fail，`review_block` 承载全部阻塞事实。合法 JSON 实质票可覆盖普通非零退出码，timeout／鉴权／限流／网关故障仍不得伪装成实质判断。
- **通道失败分类**：统一 `is_channel_failure()` 作为 normalize、decide 与 legacy 回执的唯一判据；401/403 交宿主，429 保留 `Retry-After`，5xx/408 同证据最多重试一次，timeout/network 保留 handle 并 fail closed。
- **运行身份闭环**：新增 `runtime_policy.py`，统一 task/episode/run/launch/attempt/decision/event 与 policy version。同 episode 的普通或等签 resume 保留逻辑 run/started_at 并刷新 launch/attempt；checkpoint resume 优先复用 resume plan，watcher 只接受当前 launch 的新终态写入。
- **交付与自检记账**：commit/land/delivery 分开投影；commit 成功但 land blocked/skipped 报 `partial` 并退出 11，多仓提交与 cherry-pick 每成功一步立即持久化。`selftest.py` 分开 full/sparse 与 KNOWN/SKIPPED/INCONCLUSIVE，任一变体账 INCONCLUSIVE 或运行中源码变化即 fail closed。
- **受控改进生命周期**：新增 `improvement.py`，把 observed→reproduced→proposed→approved→implementing→shadow→canary→adopted/rejected/reverted 落成 append-only hash-chain，并提供独立 head 锚；approve/adopt 必须来自交互终端、actor=host、host signature 与显式确认，`core_source` 只能记录外部补丁引用。
- **证据边界与回归**：评审桥在 快照型/本地 CLI 席 与 HTTP provider 发送前统一核对证据覆盖，缺清单、正文、来源或运行边界时本地 abstain、模型调用数为 0。合并主仓后全量回归 CORE 683/683，full 676/676、sparse 7/7，KNOWN/SKIPPED/INCONCLUSIVE 均为 0，源码首尾指纹 `ff994f7df017dc5b85ddbfeba36cbf579f5e826628dbe3f26ef1988cd0b978be`。

## 未发布 — 2026-11-30（背景水光与荧屏解耦：关屏照亮，但减轻一档）

- **用户令**：背景动效的辉光感在「荧屏 off」时也要有（理解为水光），但在 off 状态下适当减轻；荧屏 on 状态不变。
- **改法**：合成这一步乘一个屏幕态系数——`html.crt-on` 时 **1.0**（分文不动），否则 **0.72**；每帧读一次类，点「荧屏」即时生效。新增 `?bso=` 现场可调（默认 0.72，只读 URL 不写盘）。
- **实测**（1440×900@dpr2，关荧屏，各 12 帧平均、间隔 160ms）：水面区 mean 无光 **41.15**、旧满值 **45.99**、折后 **44.65**——bloom 净增量 4.84 → 3.50（−28%，与 0.72 吻合）。单帧摆动 ±1.5，必须多帧平均才判得动。
- **语义**：字光跟荧屏走（关屏即退），水光不跟荧屏走（关屏只打折）——两者不是一个开关，勿再混。
- **未动**：近/远档强度 1.40/1.10、阈值 0.45、13 抽头、字光三层、卡片 halo。

## 未发布 — 2026-11-30（字光修正：只在荧屏模式下出现；弹窗也要有字光）

- **用户两条指正**：① 字光应只在「荧屏」模式下出现；② 荧屏模式下「航次报告」与「协调视图」两个弹窗里没有字光。
- **门控收紧**：`html:not(.glow-off)` → `html.crt-on:not(.glow-off)`。关荧屏时扫描线、暗角、卡光、字光一起退；`?glow=0` 仍是「荧屏开着但不要光」的旁路。上一版把字光与荧屏解耦，方向被否：字光属于荧屏气质，关屏后不该残留。
- **弹窗字光**：`/report/<task>`、`/coordination` 是 `<dialog>`＋`<iframe>` 里的**独立文档**，父页面样式表进不去（同源也不行，此前两个弹窗确实一点光都没有）。做法：`crtSet()` 广播 `crtchange`；父页面在 `#rp-frame` 的 `load`＋`crtchange` 上跑 `syncFrameGlow()`，向 `contentDocument` 注入 `<style id="tglow">` 并切 `html.tglow`（正文三层、`code small .k .cap .lab .meta .sub .tiny .hint .note` 薄档）；关屏只摘类不删 style。
- **实测**（1440×900@dpr2，Chromium CDP）：`?crt=on` 开两个弹窗 → `frame html.class='tglow'`、`#tglow` 存在、`body` 计算值 `rgba(190,225,255,.55) 0 0 3px, …`；运行时点 `#crt-toggle` 关屏 → 帧内类立刻摘掉；再开 → 回来；`?crt=off` 直接开弹窗 → 无 style、无类、`text-shadow:none`。控制台无异常。
- **未动**：三层参数（3/10/22px，α .55/.30/.16）、卡片 halo、bloom 两档、CRT 层本身。
- **自检**：`scripts/selftest_view.py` 62/62。

## 未发布 — 2026-11-30（字光：文字自己带磷光）

- **用户指正**：上两轮调的都是背景水面 bloom，用户要的是**文字**的辉光——反馈原话「文字基本感觉不到辉光」。根因是字根本没被任何一层光照到（bloom 吃不到 DOM、卡片光只在卡框外沿）。
- **改法**：`html:not(.glow-off)` 下给 `#log/#side/#banner/#strip/#elapsed-pill` 上三层 `--textglow`（3px 锐度／10px 弥散／22px 空气感）；小字类走 `--textglow-sm` 一档，避免 9–10px 笔画粘成一片。
- **解耦**：卡片光仍跟荧屏（`html.crt-on`），字光只认 `?glow=0`。用户当天「关了荧屏」＋「字本来没光」叠在一起，才觉得一点辉光都没有。
- **成本**：静态 shadow，只在文字重排/改内容时重栅格；流式改写单卡开／关各 2 轮，156 帧、mean 16.67ms、≥20ms 帧 0，差异与噪声不可分。
- **未动**：卡片 halo 参数、bloom 两档强度、CRT 层。

## 未发布 — 2026-11-30（Bloom 后处理落地：强度 1.20／阈值 0.45，只吃背景 canvas）

- **用户令**：把「强度 1.2、阈值 0.45」的 bloom 直接应用在天明渡 GUI（8870）。
- **落点**：水面着色器内部加一条 4-draw 链——场景→FBO（全）→亮部软阈值（半）→横向 9 抽头高斯（半）→纵向（半）→`scene + bloom×1.2` 合成。`?bloom=0|off` 关，缺省开，与荧屏层／`?glow` 各自独立。
- **边界**：⛔ 只作用在画进 canvas 的像素（水面＋池底）；DOM 的字与卡片取不到样，字光仍走 CSS（`text-shadow`／`--cardhalo`），⛔ 不为了给字加光去抓位图。
- **踩坑**：离屏纹理上传/改尺寸会抢 `TEXTURE0`，把 `uFloor` 顶掉 ⇒ 下一帧拿上一帧的合成结果当池底，全屏 mean 39.37→24.72（发暗）。修法：`drawScene()` 每帧显式重绑池底，bloom 只走 `TEXTURE1/2`。
- **成本**：1440×900 @dpr2（canvas 1386×866）开／关各 3 轮，均 156 帧、mean 16.67ms、p95 16.7、≥20ms 帧 0——净增 3 个半分辨率 draw，落不进帧间隔。
- **双尺度（同日，用户报「辉光感不明显」）**：单档只有一圈匀薄的光，像描边不像光。加远档——半分辨率结果降到 1/4 再跑一轮 13 抽头，近档贴亮部、远档给弥散。默认抬到 1.40/1.10，阈值仍 0.45。mean 41.19→43.90（+11.5%），三档配置均锁 60fps。⛔ 不靠抬强度换观感（1.70/1.40 已开始发糊，mean 44.81）。现场 `?bs1=`／`?bs2=`／`?bt=` 可调。
- **观感**：全屏 mean 39.37→41.49（+5.4%），std 28.43→30.82，增量集中在焦散亮线附近。
- **改 13 抽头（同日，用户令）**：9 抽头（半径 3，σ≈1.5）光晕紧、边缘有半圈台阶；改成 13 抽头（半径 6，σ=2.5，权重归一 1.0000），散布距离翻倍、自然衰减到零。mean 41.49→41.19（能量摊开），帧时间不变（开 154–156 帧、mean 16.67–16.88、p95 16.8）。

## 未发布 — 2026-11-30（GUI 卡在「正在读取」：严格模式里往定时器 id 上挂属性）

- **现象**：用户报「这个 gui 不对」。8870 上看到侧栏多张卡叠在一起、文字重影、永久停在「暂无任务卡／容量读取中」，底图水印压着。
- **根因**：`_retune()` 用 `_pollTimer._pace=pace` 记节奏。浏览器里 `setInterval` 返回**数字 id**，而该脚本块开头是 `"use strict"` ⇒ 每次重排轮询都抛 `TypeError: Cannot create property '_pace' on number 'N'`。异常发生在排程之后、赋值之前，下一次比较读到 `undefined` ⇒ 每次鼠标移动（6 个事件都绑了 `_markActive`）都 `clearInterval` 重建，1.8s 的轮询永远等不到第一次落地，于是永远停在初始空态；中途渲染被异常打断，就有了叠影重影。
- **改法**：节奏单独用变量 `_pollTimerPace` 记；定时器 id 只做 `!==null` 判断与 `clearInterval`，⛔ 不再当对象用。
- **闸**：`selftest_view.py` 新增 `test_poll_timer_id_is_not_used_as_object`——变量名带 `timer` 的一律不许出现属性赋值（变异验证：改回坏写法该测试必红）。自检 62/62。

## 未发布 — 2026-11-30（危害行标签随缘故：触礁≠候着）

- **用户指出的逻辑错**：`status`／`run` 的航海日志里，stuck 那一行不论缘故一律写作「触礁」——于是 `preflight_refused`（出港文书没齐、拦门沙外候着）被记成撞了礁。船没撞上东西，那只是等条件。
- **改法**：新增 `NAUTICAL_HAZARD_LABEL`，标签按 `reason` 给——候潮（预检未过）／触浅（趟数用尽）／缺煤（成本到线）／越界（越权）／测浅（测试红）／候裁（评审意见不一）／错港（目的港不认），认不出的退「受阻」。`[reason=…]` 真值锚点不动，`--json` 与回执不受影响。
- **顺手**：`status` 的汇总句「N 张触礁抛锚」改为「N 张抛锚待援」——那 N 张里本来就有候潮、缺煤、候裁的。
- **反向用例**：`selftest.py` 新增一条——`preflight_refused` 必须出「候潮」且全文不得含「触礁」，`attempts_exhausted` 出「触浅」，未知缘故退「受阻」。

## 未发布 — 2026-11-30（骨架辉光 1.30.41：清掉暴露出来的外向阴影）

- **问题**：用户报「多了一个暗色透明的正方形框」。删 `clip-path` 后，原来被它整条裁掉的**外向**阴影露了出来——`0 0 0 1px rgba(0,0,0,.65)` 与 `var(--shadow)`（`0 18px 50px` 黑 .55）。小卡（`#elapsed-pill` 那种 43×42）被两道黑晕一围就成了暗色方框，`#side` 里的卡际也压出暗带。
- **改法**：这两道外向阴影本就没渲染过，直接删干净，只留 inset 高光＋`var(--cardhalo)`；⛔ 不补回 `clip-path`（会把新辉光一起裁掉）。
- **口径**：观感回到 1.30.39；光仍随卡片同帧绘制。自检 61/61。

## 未发布 — 2026-11-30（骨架辉光重做：卡片自带外发光，零延迟）

- **问题**：上一版把光晕做成独立 `#halo` 层、按 rect 摆亮边，靠 ResizeObserver／MutationObserver 跟随；对得准但慢半拍（120ms 防抖＋下一帧），切换时能看见光圈追卡片。
- **改法**：光直接长在 `.card` 自己的 `box-shadow` 上——同一帧绘制，零延迟、零 JS、零观察器。代价是删掉主页面 `.card` 的 `clip-path`（外阴影会被裁掉），圆角交给已有的 `overflow:hidden`＋`border-radius`，观感不变；报告页 `/report` 是另一份样式表，不动。
- **弃路（实测）**：画布预烘贴图会错位；`filter:drop-shadow` 打在半透明玻璃卡上会把整卡连字糊成雾（40.15→52.18，+30%）；独立亮边环层慢半拍。
- **口径**：静态 `box-shadow` 只付一次绘制、不逐帧重绘；全屏亮度 38.54→39.41（+0.87）。开关沿用 `?glow=0|off`，随 `html.crt-on` 与 1× 屏一起降级。
- **边界**：不改判据、不改状态机；口径重写进 `references/crt-shader.md` 第九条。

## 未发布 — 2026-11-30（骨架辉光：亮边环跟随布局）

- **做法**：`#halo` 里按各容器真实 rect 与圆角摆一圈 2px 亮边，整层 `blur(7px)`＋`screen`，`z-index:4`（压过扫描线、弹窗之下）。全屏亮度 +1.15（40.15→41.30），文字不受影响。
- **为什么不是预烘**：容器动态变（卡片增删、行数增减、告警条进出），烘一次必过期；容器也是动态的，所以改成「布局一变就重摆」——`ResizeObserver` 盯尺寸、`MutationObserver` 盯子节点增删，120ms 防抖，帧内零成本。⛔ 不观察文本节点。
- **两条弃路（实测）**：画布低分辨率贴图会与真实外框错位；`filter:drop-shadow` 打在 `.card` 上会因半透明玻璃把整卡和字一起糊成雾，全屏亮度 +30%。`box-shadow` 也不行——`.card` 的 `clip-path` 会把外阴影裁掉。
- **开关**：与水面辉光同一个 `?glow=0|off`；`devicePixelRatio<1.5` 不摆；荧屏关时随 `html.crt-on` 一起消失。
- **边界**：不改判据、不改状态机；口径补进 `references/crt-shader.md` 第九条。

## 未发布 — 2026-11-30（写卡留白／来源与元指令／拆并血缘／岸上日志／手记人话）

- **写卡四约定·默认朦胧（用户令）**：除「机械修改」与「用户明确指令」两种情形，卡上只写为什么做、什么算成、哪些线不能碰；改哪几个文件、分几步、命名与手法留给船员。为的是留出可发挥空间与**无证渔获**。边界写死：仍须落在 `allowed_paths`、⛔ 碰保护路径与禁忌、计划外所得单列 `evidence`，⛔ 拿它扩边界或充验收。全文见 `references/card-fields.md` §写卡四、五约定。
- **写卡五约定·来源、元指令与血缘**：新字段 `source`（kind/ref/note）、`user_intent`（用户原话，⛔ 不许改写）、`lineage`（`split_from`／`split_into`／`note`）。三者都只校形状、只做显示，⛔ 不进 `ready` 合取与裁决；优先级写明「agent 写入的 acceptance 为先」。
- **预检加两条警告**：`acceptance_outside_allowlist`——验收里点名的绝对路径不在本卡 `allowed_paths` 内（拆/并卡后最常见的残留）；`lineage_card_missing` / `lineage_card_not_pending`——血缘点到的卡读不到，或已 committed（拆过去没人执行）。都只报不拦，码表由 10 条增到 12 条。
- **并行器加拆卡候选**：一张卡的坞位整组被另一张卡裹住时给一行提醒（例：某卡 H 组要改别人家 references），⛔ 不并卡、不写回、不动批次。判定用有向包含 `_nests`，⛔ 复用双向的 `_same_berth`（会分不清「同一处」与「借一角」）。
- **岸上动作进日志（补 GUI 盲区）**：`host_seat.py` 签字、待签（同轮只记一次）、`aurora land` 接入正本，都往 `loop.log`＋`loop.jsonl` 双写一行；此前这几步发生在 `run` 之外，GUI 整段没有字。
- **手记人话化**：`loop.log` 里大量无 event 的裸行以前一律落「记」＋机器原文；新增 `_PLAIN_RULES` 与 `_keeper_plain()`（约 28 条前缀规则＋STOP 归因），纯本地匹配、零模型调用、零网络，认不出才回原文。原文仍可从 title 与「原文」切换查看。
- **旁白回到日志（1.30.25 反向修正）**：手记态曾把撰稿行整行隐掉，实测「维护员自己的话」几乎看不到；现改为照常出、只留最近 6 条、斜体浅色区分。`selftest_view.py` 对应用例改为断言新行为。
- **九张未竟卡按新规范改写**：`aurora-perf-p1`、`bili-dm-ledger-refit-p1` 与七张互学卡补 `source`／`user_intent`／`lineage` 与留白段；三张互学卡记 `split_from`，枭视卡记 `split_into`。
- **内部判据库钉到卷**：`aurora-perf-p1` 的「结构一页」改按 `内部判据库/references/结构篇-框架.md` 五件套组织，并写明角色／步骤／谁替谁三件必须讲清。
- **自检**：`selftest_view.py` 61/61 通过。`selftest.py` 本轮 `SELFTEST_INCONCLUSIVE reason=runner_exception`——卡在 detached `watch --follow` 的 5 秒等待（与本轮改动无关：本轮未动 `watch`／detached／launch 任何一处），⛔ 不记 PASS，待下次复跑。

## 未发布 — 2026-11-30（荧屏层盖住弹窗 ＋ 水面源内辉光）

- **弹窗覆盖**：航次报告／协调视图是 `<dialog>`，top layer 天然压过 `#crt`，扫描线到弹窗边界就断。补 `html.crt-on #report::after`（`z-index:9`、`pointer-events:none`、`border-radius:inherit`，暗角 `.26`）；`--p`／`--a` 上提到 `:root`，与 `#crt` 共用一份，⛔ 不复制第二套参数。开关挂 `<html>` 类，⛔ 不挂 `<dialog>`——脚本执行时 `<dialog>` 尚未解析，初始化会漏。像素级验证：关态列灰度全 `6`、开态 `3/6` 交替。
- **水面辉光**：⛔ 不是后期 bloom（4 pass、多 2 个 FBO、首帧多编译 30–80ms）。焦散本就解析得出，把同一条高光瓣在指数上摊开两级：窄瓣 `pow(nl,2600)` 仍是那颗星，宽瓣 `pow(nl,180)/pow(nl,700)` 给晕，`col += vec3(.82,.94,1)*halo*.30`。多两次 `pow`，⛔ 不多 draw／FBO／纹理读。`pool.glow` 缺省开，`?glow=0|off` 关。
- **实测**：M1 Pro／ANGLE Metal，1308×917≈1.2MP 单 pass，每帧 `readPixels(1×1)` 强制同步、各 80 帧两轮均值——关 2.656ms、开 2.812ms、**增量 +0.157ms（+5.9%）**。绝对值的 2.6ms 含同步往返，别当渲染耗时；`gl.finish()` 在 ANGLE 下不阻塞（会得 `0.001ms` 假数），`--virtual-time-budget` 下 `performance.now()` 不前进，两者都不能测时。
- **边界**：不改判据、不改状态机；口径补进 `references/crt-shader.md` 第七、八条；`selftest_view.py` 60/60。

## 未发布 — 2026-11-30（GUI 荧屏层：扫描线＋暗角，默认开）

- **背景**：把 RetroArch 那套荧光屏后处理套到 GUI 上到底值不值，前一轮已按 pass 数与输出分辨率判过档（口径在 `references/crt-shader.md`，样图 `docs/crt-sample.html`）。
- **落法**：⛔ 不是 GLSL 后处理——本页 UI 是 DOM，整屏过着色器得先把整页栅格化，每帧几十毫秒，正是该避免的那件事。改为 `#crt` 合成层：`::before` 扫描线（周期 `2.5/devicePixelRatio` CSS px，暗部 45%，`.42`）＋`::after` 暗角（`rgba(0,0,0,.30)`），`pointer-events:none`、`z-index:3` 压在 `#ui` 之上。
- **开关**：顶栏「协图」旁新增「荧屏」胶囊，`aria-pressed` 表达开合；`?crt=on|off` 覆盖，否则认 `localStorage['aurora.crt.v1']`，都没有则默认开。
- **降级**：`devicePixelRatio < 1.5` 一律不挂层——2.5 设备像素的明暗栅格压在小字笔画上只会变糊，这不是「轻一点」，是负收益；按钮转灰并在 `title` 里说明，`?crt=on` 只作本地调试。
- **开销**：该层是静态合成，静止时零重绘、不占帧，因此⛔ 不与 `?fx=` 同档调度（那条联动只适用于「每帧重算」的 GLSL 版）。
- **边界**：不改判据、不改状态机、不动报告弹窗（top layer 本身在覆盖层之上）；`selftest_view.py` 60/60。

## 未发布 — 2026-11-30（长航次主动播报与可恢复独立发船）

- **事故**：前台启动器被外层 7200 秒时限终止，引擎与 GUI 一样被进程组带走；航次停在 `reviewing`，没有回执。监听只等 PID 消失，发现过晚；待签字只给一句提示，用户还要重问完成了什么。
- **独立发船**：`run --detach` 以新 session、DEVNULL 和日志启动引擎与监视器，`evidence/launch.json` 保存 PID／命令／日志／状态；登记锁＋真实 PID／run 锁双重查重，终态也不覆盖仍存活的 watcher。健康核对必须看到本轮新写入，不拿旧 `current_run` 或旧终态冒充已发船。
- **可靠落盘与监听**：`task.json`／`launch.json` 等 JSON 改为同目录临时文件、fsync、保留模式后原子替换；监听容忍缺失／半写 JSON，只把新写入的终态当本轮靠岸，旧终态＋引擎死亡归 `engine_interrupted`。待签字等提前停卡的 `run --json` 也输出已落盘回执，stdout 不再空手。
- **主动监听**：全部状态变化入 `.aurora/notifications.jsonl`；`watch --follow` 输出状态、待签字、停滞与引擎中断。默认 1800 秒无阶段心跳报停滞，可调；只报告，不判死活或改裁决。
- **评审证据不再平均稀释**：本地 CLI 席 证据包升到 120k 字符预算，diff 按 hunk 拆分；本 skill 的 AST 改动函数正文、脚本／测试、交付账依次优先，长块按长度加权并保头尾。61130JA 实测 60 个改动对象时，关键 `parse_review_verdict`／`evaluate_escalation`／`legacy_exit`／修复分支全部进入 92,669 字符提示；文件清单、正文与来源覆盖闸不变。
- **待签字简报**：首次 `waiting_host_signature` 立即写 `evidence/waiting.md` 并强提醒，列本轮机器闸、改动、票、缺口和签字／续跑／提交命令；按 run/episode/证据指纹去重，简报走 stderr，`run --json` stdout 保持纯 JSON。
- **断点恢复**：无回执的外层中断只从命令一致的成功实现／修复及其后成功 build/test 活账恢复；build/test 的测试前后指纹均须等于当前工作树且无漂移。恢复只免重跑实现器，其余闸与人工签字照常；证据不足或被改动就重跑实现器。
- **边界**：不自动签字、commit、push、发布或同步镜像；不删除／放宽既有测试、保护路径或证据边界。新增回归覆盖待签字时序与 JSON 纯度、中断恢复与篡改失效、启动器进程组死亡后的真实 PPID=1 与 PGID=PID（macOS 不拿 `ps sess` 当唯一判据）、活引擎与终态 watcher 重复拒绝、旧终态不冒充新靠岸。
## 未发布 — 2026-11-30（评审 JSON 契约与停修边界）

- 面板与 legacy 评审共用 JSON 字段解析，支持 pass／fail／abstain／split，保留旧文本兼容；非法 JSON、缺字段、非法枚举显式记 unknown／invalid。
- abstain、unknown、invalid、reviewer_unavailable、waiting_host_signature 不再凑 pass/fail 一致或触发实现器修复；只有有效实质 fail 才进入有上限的修复循环。
- 新增 17 份真实输出夹具与端到端正反回归；快照型执行器的缓冲 JSON 默认不按 stdout 静默杀沿用既有实现与回归，未重复造一套。
- 独立复审补修：`status=reviewer_unavailable` 即使误带 `verdict=fail` 也不进实质 fail；评审指纹漂移立即清空修复许可，不能借下一轮修复覆盖变化后的证据。


## 未发布 — 2026-11-30（提交即接入正本：land）

- **现场**：`commit` 只往 worktree 的分支上提交，卡进 `committed` 就停住，正本（`--repo` 当前检出分支）永远看不到这批活。2026-11-29 那批来雪亭互学改进躺在 `aurora/mutual-learning-lescio-p1` 上过了一夜：要人先认出「这笔在哪」，再看「能不能整支合」——而那条分支混着别的卡，最后只能手工挑 20 个文件搬进正本、再按发布流水线重做一遍。
- **修法**：提交成功后自动 `land`——把该分支上**还没等价合入**的提交（`git cherry` 的 patch-id 口径，天然幂等）逐个 cherry-pick 进正本当前分支；`landed{branch,base,commits,head,at}` 写进 `task.json`，状态仍 `committed`（⛔ 状态机不新增一态）。
- **三条不硬来**：① 正本暂存区有未提交改动 → 拒；② 要改的文件正是正本里人的未提交改动 → 拒；③ cherry-pick 冲突 → `--abort` 回滚、分支原样保留。自动接入失败不连坐已成功的提交：`commit/autocommit` 仍返回 0，但明确报“提交成功、尚未接入正本”并给出续跑命令；单独 `land` 返回 3。⛔ 不回滚别人的提交、⛔ 不强推。
- **开关**：卡上 `land:false`、`AURORA_NO_LAND=1`、或 `aurora commit/autocommit --no-land`。手动补落：`aurora land --task <id> [--json]`。已接入、无需重复、主动跳过、被阻塞（含冲突）四种结果输出；外部仓提交明确说明未接入 `--repo` 正本。手工解冲突改变 patch-id 后，以 `landed.commits` 登记原提交去重；脏保护只查尚未接入的提交，不拿已落地文件误拦后续提交。
- **回归**：`selftest.py` 新增 `_land_probe` 38 例（接得进去／重复不重复提交／手工解冲突后不重复且账不丢／已落地脏文件不误拦／暂存区脏拒收／同文件脏拒收／冲突 abort 后 HEAD 不动且无残留、分支保留／旧 landed 账不误导本次回退），整树自检 RC=0。GUI 地址流恢复后 `selftest_view.py` 59/59。未 push／未发布／未同步镜像。

## 未发布 — 2026-11-29（宿主交接校验、评审覆盖与本轮边界）

- **宿主交接先验后直通**：统一校验 `files_changed`／`gates`／`why_host` 与可选工作树指纹；坏单不再复用旧实现或跳过实现器航道，正常走容量与航道预检后保留旧回执、以 `host_handoff_invalid` 停卡并退出 3。合法旧单未声明指纹时仍可继续，但 `loop.jsonl` 明确记 `fingerprint_verified=false`。
- **评审证据包覆盖自检**：发送前核对完整文件清单、每份正文标题、来源 ID、首／中／末样本和本轮运行边界；任一项缺失即本地 abstain，模型调用数为 0。总预算能完整容纳时不再按固定比例裁文，超预算才分块并保留头尾。
- **本轮身份进入评审输入**：提示写入 `run_id`、起始时间、当前阶段、评审证据指纹、当轮产物清单与历史参考；旧轮报告只作历史参考，不得冒充本轮事实。
- **冻结回归**：整树源码／文档指纹前后一致；`selftest.py` **543/543**、`selftest_view.py` **51/51**，均 RC=0。未 commit／push／发布／同步镜像。

## 未发布 — 2026-11-29（GUI 常驻生命周期与正式入口）

- **事故**：把前台 `aurora_view.py` 直接交给 agent 后台任务，工具到 7,200,000 ms 上限后终止进程组，8870 页面随之消失；GUI 本身并未崩溃。
- **修法**：新增 `aurora.py view`，启动与关闭都走正式入口；`ensure_view()` 用独立 session、DEV stdin、日志重定向脱离启动器，返回前以 `/api/health` 复核。支持显式 `--port`／`--host`，默认仍固定 8870、同仓复用、占用不静默漂口。
- **回归**：临时仓＋空闲端口实跑——启动器已退出，GUI PPID=1、SID=PID，`/api/health` 与首页均 200；正式 `view --stop` 能收干净。GUI 自检 **51/51**。

## 未发布 — 2026-11-29（自检隔离、通道根因与协图弹窗收口）

- **全量自检可判定**：同一源树单实例锁；起止源码／文档 SHA256 不同、运行器异常或中断统一 `SELFTEST_INCONCLUSIVE`（exit 3），⛔ 多开重试挑绿。执航号测试改自造卡，发布副本不依赖开发机历史账。
- **通道错误归因**：本地 IDE 桥 桥保留 `root_cause`、`upstream_status`、`credential_missing`、`model_called`、`fallback_used`；桥 502 不覆盖上游 401，缺 key 明示尚未真实调用且未回退。
- **协图弹窗**：嵌入模式隐藏内页页头与「返回航海日志」，不再 GUI 套 GUI；协图容器与主 GUI／报告弹窗共用暗色变量、玻璃卡与骨架。
- **执航胶囊**：移除时钟；船名／航次／耗时强制单行，耗时不可收缩，⛔ 用换行掩盖拥挤。
- **验证**：隔离副本全量 **493/493**、起止指纹一致；GUI **50/50**；1440／1280／960／390 四宽实测无时钟、全 `nowrap`、耗时在条内；协图可见内页头 0；桥缺 key 回执字段实测齐。

## 未发布 — 2026-11-29（写卡角色默认继承，不固化当前席位）

- **写卡纪律**：`implement_command`／`fix_command`／`review_commands`／`sailor_model`／`reviewer_models`／`panel_commands`／`crew` 默认全部留空；只有用户明确指定本卡角色时才覆盖。SKILL 最小示例、字段速查与 intake 文档同步。
- **运行时继承**：收卡、预检与发船在内存中补全局角色，⛔ 不把默认命令写回卡面；旧卡显式覆盖继续有效。字段缺失与显式 `""`／`[]` 分开：后者是有意置空，不被默认值回填。
- **验证**：隔离仓库验证默认继承、显式角色优先、卡面不固化；后续隔离副本全量 **493/493**、GUI **50/50**，`git diff --check` 通过。

## 1.32.0 — 2026-11-29（更表—部署表—全员号令＋可执行轻巡狩）

- **真实计划阶段**：每卡生成版本化 `plan.json`，含所有权、步骤、验收指纹与重规划触发器；可选 `plan_command`／`replan_command` 让强模型只读规划与修计划。连续同类验证失败会发 `replan_requested`，⛔ 不改验收、不直接放行。
- **全员号令板**：`.aurora/board.jsonl` 支持具名接收者、协调类型、证据引用与依赖键；`aurora board` 可读可发。号令板只有协调权，ready／commit／push 仍走原路径。
- **等待与唤醒**：卡上 `depends_on` 显式声明 task／证据条件；未满足进入 `waiting`，不占航道不烧模型，满足后轻巡狩恢复 `pending`，持续调度自动续发。
- **轻巡狩有执行能力**：默认只读；`patrol --execute` 与持续调度只清确死占位、复用脏保护回收终态干净 worktree、唤醒已满足依赖。⛔ 不杀进程、不碰脏树、不删 evidence、不改系统设置。
- **独立协调页**：`/coordination` 看更表版本、号令板、依赖与唤醒；`/` 默认仍是现有航海日志，两页可来回切换。
- **验收**：全量 `selftest.py` **483/483**，GUI **46/46**；8870 实跑 `/` 与 `/coordination` 均 200，默认页与双向链接、协调 API 均核实。

## 1.31.0 — 2026-11-29（内置轻巡狩与全天候自适应并发）

- **开源零依赖巡狩**：新增 `patrol.py`，统一采集负载、内存、磁盘、进程与航道占位；报死占位、陈旧占位与跨样本疑似无进度。只读，不杀进程、不卸载服务、不改系统设置；外部巡狩Lustratio 不再是前提。
- **全天候调度**：不看钟点；升档需连续 2 次采样支持，资源变紧一次即降。macOS 用系统输入空闲读数识别活动并降档；其它平台／失败记 `unknown`，不谎称无人使用。
- **真实资源预算**：按任务 `resources.memory_mb/disk_mb` 扣在航与占位需求；`cost_ceiling` 与 `total_timeout_seconds` 不再冒充资源需求或强制独航。改执行器、显式 exclusive、同坞与资源组仍串行。
- **稀疏文件不再虚报磁盘**：`footprint_mb`／整仓检出按 POSIX `st_blocks` 真实块占用，不再只看 `st_size`；本机 Docker.raw 实测逻辑 471,482 MB、实占约 6,181 MB。无 `st_blocks` 的平台回退逻辑大小并明确标注。
- **入口**：新增 `aurora.py patrol [--json]` 与 `aurora_parallel.py --watch [--interval N]`；后者每批后重采样续发，未全 ready 即停等复核。GUI 航道卡显示自适应档位、窗口、用户活动与巡狩异常。
- **边界**：人工 commit／push、路径白名单、评审、权限与预算闸不变。
- **回归**：全量 `selftest.py` **465/465**，GUI `selftest_view.py` **45/45**；覆盖高低负载、读数缺失、活动 unknown、迟滞逐档升／立即降、长任务不独航、真实冲突、外部巡狩缺席、稀疏文件与匿名跨样本游标。

## 1.30.65 — 2026-11-29（61128SA 收航事故防呆：clean 拒收待签字卡＋rev-list 判据修正）

- **事故**：61128SA 收航时手动 `clean --task` 先于 `commit` 签字执行，ready_to_commit 的卡被写成 `cancelled`（假记录）——autoclean 名单注释早已写明这个语义是有意为之，但手动 clean 路径没有同样的闸。
- **防呆闸**：`clean --task` 对 `ready_to_commit` 且**分支上无独有提交**的卡拒收（exit=10），给两条出路（commit 签字正路／`--force` 交互确认丢弃）；分支已有独有提交的卡（活已落盘、只差 state 归位）仍走原路径回收并写 `committed`。
- **判据修正（连带发现的既存 bug）**：`_branch_has_commits` 原用 `rev-list --count <branch>`，数的是分支尖端可达的**全部**提交（历史底座也计入）⇒ 判据恒真，B4b 的 base 永远 None，岔路里未合入的提交漏判脏。改为 `rev-list --count <fork_point>..<branch>` 数独有提交。
- **回归**：临时 repo 实测三态——无 force 拒收（rc=10、state 不被污染、worktree 保留）、dry-run 放行、`_clean_dry_run_probe` 5/5；全量 `selftest.py` **454/454** 真跑零 FAIL。

## 1.30.64 — 2026-11-29（GUI 首屏与航次切换提速）

- **实测瓶颈**：30 张卡各起一次 `ps`，`/api/state` 单次 1.7–4.0 秒；前端每 1.8 秒全量轮询，点击切换也等这份响应。
- **服务端**：整轮只读一次进程快照，所有卡共用；状态快照 2 秒 TTL＋单飞重算，过期时不并发击穿、不返回空对象。
- **前端**：点击先用已有快照立即换卡，再后台刷新；请求记录发出时的航次，旧响应不得覆盖用户后来选中的卡。
- **实测**：修复后 8870 的 `/api/state` 连续三次 **9.0／3.9／5.7ms**，首页 **2.5ms**；冷聚合从约 1.7s 降至约 0.19s。
- **回归**：新增单次 ps、缓存复用、失败释放、切换即时渲染与旧响应隔离；`selftest_view.py` **44/44**，全量 `selftest.py` **453/453**。

## 1.30.63 — 2026-11-29（61128QA：提交闸不误拦引擎日志）

- **病灶**：`ignored_paths()` 看见 worktree 根部被忽略的 `loop.jsonl`，提交闸把它当白名单外产物；但越界扫描早已用 `_is_engine_artifact()` 排除同类过程件，两处判据不一致。
- **修法**：提交闸复用同一引擎过程件判据；日志保留在盘上，不提交、不删除、不扩白名单。
- **同族补漏**：`git status --ignored` 的目录形式 `__pycache__/`、`dist/` 也按产物识别，⛔ 只认目录里的文件而漏掉目录本身；验收指纹同样排除引擎过程件，避免提交前新增 `loop.jsonl` 被误判为业务内容漂移。
- **回归**：真实 commit 夹具加入被忽略的 `loop.jsonl`，断言不卡且不进提交；白名单外真实文件的拦截不变。

## 1.30.62 — 2026-11-29（全批优化：测对树、判据单源、报告分栏、pid 探活）

- **build/test 测的是被验那棵树**：命令里写死的主仓绝对路径改指向 worktree，并递 `AURORA_WORKTREE`。
  旧版 `test_command` 指向主仓 ⇒ worktree 改动从没被自己的 selftest 验过，主仓别的会话一动卡就红
  （61128SA 连踩三次：SKILL 行数、quarantine 术语、船名权重）。改写带边界：系统路径、相对路径、
  「主仓是另一路径前缀」一律不动。
- **缓存／构建产物判据只剩一份**：`ignored_paths`／`worktree_fingerprint`／`scan_violations`
  原各写一套目录表（4／15／9 项），同一份改动三处结论相反。合并为模块级 `_is_tool_cache`，
  并补齐 `dist/`、`build/`、`.next/`、`target/`、`coverage/` 等构建输出；`src/cache.py` 不误伤。
- **报告分栏**：`result.md` 只放 build/test/goal/attempts/fingerprint 等可独立核的事实；
  Reviews／Acceptance／Escalation／Violations／Independence 与 gaps 栏另写 `verdict.md`。
  评审桥不读 `verdict.md`，旧卡里的结论行仍由 `_strip_self_verdict` 剥掉（双保险）。
  根因：评审拿自己上一轮的 verdict 当证据，六轮循环不产生新信息。
- **探活优先用占位账 pid**：`reserve_lane` 本就写了 `os.getpid()`，现在先 `kill -0` 精确判，
  ⛔ 不再为每张在航卡各扫一次 `ps -axo`；pid 已死或没记账时才回退全表，--repo 隔离判据保留。
- **判据档**：新增 `artifact-single-source`、`test-target-worktree`、`report-fact-verdict-split`、
  `probe-by-reserved-pid` 四条；`gap-column` 的 proof 随分栏改指 `verdict.md`，索引重生成 29 条。
- **回归**：新增 12 条（产物单源／命令改指／报告分栏／pid 探活）；旧断言中读 `result.md` 找结论的
  四处改读 `verdict.md`。全量 **451/451 PASS**。

## 1.30.61 — 2026-11-29（61128QA：在航判据同时核卡号与仓库）

- **病灶**：自检子进程与主卡使用同一 task id，但 `--repo` 指向临时隔离仓；旧版先匹配 `--task`，把它误算成主仓在航，独航卡反复 `lane_unavailable`。
- **修法**：显式 `--repo` 先决定仓库身份，指向别仓的同卡进程直接排除；同仓同卡仍算在航，缺省 `--repo` 的旧调用保持兼容。
- **回归**：新增隔离仓不占道／主仓仍占道／缺省 repo 兼容 3 条；修复后 61128QA 不再被 P2 自检子进程误挡。

## 1.30.60 — 2026-11-28（首航权限提示与每次 run 的可点击 GUI 地址）

- **首次运行先讲执行权限**：`setup.py` 首屏与 `.aurora/FIRST_RUN.md` 明说：可信仓库里最好开放 YOLO／自动批准，否则长航次可能多次等批准；由用户在宿主设置里自行选择，向导不改权限，也不绕过测试、评审、越界阻断与人工提交／推送闸。
- **每次 run 输出可点击地址**：本机／局域网／固定 `.local` 名（若可得）各自独立成行，URL 后不接说明；同仓复用一页、不重复弹标签。局域网地址只代表监听与路由读数，不冒充同网设备已连通。
- **探活裁剪补真回归**：本轮不执行水手时，旧缓存里的 sailor 失败也退出本轮 fallback／needs_reassign，⛔ 不探活却仍被历史红卡住。
- **自检隔离修复**：卡级船员用例结束后恢复临时 `AURORA_CREW_HOME`，不再让后续宿主／指纹用例读真实配置；最小卡夹具先提交卡文件，避免自造指纹漂移。
- **启动健康面**：新增 `/api/health`，启动／复用探活只核进程与仓库身份，不再为 30 张卡重复聚合 `/api/state`；启动窗 15 秒。实测冷启 **0.38s**，本机与局域网首页、健康端点均 HTTP 200。
- **验证**：最终全量 `selftest.py` **426/426、RC=0**；`selftest_view.py` **41/41、RC=0**。更新复用不弹窗、固定端口占用、船员 title、总趟数展开等已过期断言，不改回现行交互。

## 1.30.59 — 2026-11-28（61128SA 排障：按执行者探活、只读诊断、测试版本身份）

- **水手改 WorkBuddy GLM 档位**：用户称 `oc-wb-glm-5.4`，本机实际引用 `wb/glm-5.4`；`~/.config/aurora/crew.json` 首选与 fix 均改 通用 CLI 宿主，保留原 fallback。通用 CLI 宿主 不支持 `--cwd`，工作目录由 `run_command(cwd=worktree)` 传入；实测回「在的」、`finish=stop`，天明渡探活按 `landing_unverifiable` 放行记账。

- **按本轮执行者探活**：`implementer=host` 且交接单已在，或 `can_skip_implement=True` 时，sailor 不执行也不深探／fallback；记 `skipped=True, ok=None, reason`，实际评审席仍走原闸。旧日志两轮各等至少 150 秒，新定向卡水手探活 0 次、评审照跑。
- **doctor 真只读**：不再创建 `.aurora` 与探针文件；权限只报现有目录的 `os.access`。可选增强复用真实 `crew_harness.detect_harnesses()`，⛔ 不虚构 rich 渲染、不把 CLI 在册当模型可用。
- **测试证据钉版本**：build/test 启动与完成各记 worktree 指纹，漂移则本轮判红；⛔ 旧树 rc=0 冒充新树通过。
- **回归**：宿主交接／旧实现复用／测试漂移／doctor 零写入等定向用例通过；全量结果以本轮日志为准。

## 1.30.58 补记 — 2026-11-28（切航次：执航对齐航次，结束差 <1s）

- **用户最新口径**：航次切换按钮同时触发两牌时，航次逐字牌保持完整滚动、**不收束**；执航结束时刻与航次相差 **<1s**。此前「执航固定短翻 1–4 页、可先结束」的理解已撤回。
- **改法**：`playFlapChars` 按真实起止字符与错峰计算航次时长并返回；`playFlapWhole` 据此随机选择可达页数，最后落目标船号。短航次少翻，长航次多翻，⛔ 不再写死 1–4 或 30–38 页。
- **验证**：新增视图回归通过；长航次模型 `2870ms` 时执航 `2340–2670ms`，差 `200–530ms`；短航次浏览器实测结束差约 `239ms`。既有 4 条视图失败与上一轮相同，非本次引入。

## 1.30.58 — 2026-11-28（水手回落链接受 landing_unverifiable）

- **用户令**：水手探活失败时改派 `GUI 通道-gml-flash` 再开船。实测 `GUI 通道-gml-flash` 不是快照型执行器的合法
  模型名；本地 AI 通道里对应的是 **`GUI 通道二号/GLM Flash 档位`**（经 通用 CLI 宿主，x0.8 档）。
- **实测**：`通用 CLI 宿主 run ... --model GUI 通道二号/GLM Flash 档位 --standalone --auto --format json`
  回「在的」、`finish=stop`，冷启约 100s。⛔ 必须带 `--standalone --auto`，否则 headless 停在权限门。
- **配置**：`~/.config/aurora/crew.json` 的 `sailor.fallback` 加这一条。
- **修的真缺口**：`resolve_fallback` 只认 `ok is True`，而 通用 CLI 宿主 回执不带模型身份 ⇒
  `probe_role` 返 `ok=None + unverifiable` ⇒ 回落链**永远判 no_channel**，配了也白配。
  现在 `landing_unverifiable` 也算可用，并落 `_fallback_landing_unverifiable` 留痕，⛔ 不冒充「核过落档」。
- **新增 2 条回归**：unverifiable 算可用／真失败仍判 no_channel。

## 1.30.57 补二 — 2026-11-28（save_task 以盘上真源当底，清空改显式参数）

- **问题**（实测浮龟卡）：`record = dict(task)` 拿**索引**里的旧声明当底，把盘上已推进的字段盖回去：
  `worktree` 被写成 `None`（磁盘上 worktree 与分支都在 ⇒ resume 报 `worktree already exists`）、
  `max_attempts` 被写回 2（人改到 4 仍判「已达上限 2/2」卡死）。
- **改法**：先读盘上 per-task 当底，再用传入值覆盖，且**剔除 None 哨兵**；
  「清空 worktree」从「传 None」改成显式 `clear_worktree=True`——不覆盖与清空是两件事。
- **回归**：`clean` 收完 worktree 后指针必须清空（4 条既有用例背书）。

## 1.30.57 补记 — 2026-11-28（要点每行两个点：优先级与盒子两处都错）

用户报「每一条信息前面还是有两个点」。查下来是两个原因叠在一起，只改一个不够：

1. **优先级**：全局 `li::before` 是 `(0,0,1,1)`，`.pts li::before` 也是 `(0,0,1,1)`，
   而全局那条写在后面 ⇒ 它赢，橙色圆点照样画。改成 `.pts li.top::before,.pts li.sub::before`
   （`(0,0,2,1)`）才压得住。
2. **盒子没重置**：全局那条不只是 `content`，它还有 `width/height/.32em`、`background:var(--state)`、
   `border-radius:50%`、`top:.62em`。只改 `content` 与 `display` 的话，橙色实心圆还在，
   新加的「·」就叠在它上面。必须把整个盒子重置：`width:auto;height:auto;background:none;
   border-radius:0;top:0`。

- 实测（`getComputedStyle(li,'::before')`）：`background` 透明、`border-radius:0`、尺寸不再是 .32em 方块，
  每行只剩一个「·」（子项「◦」）。
- 回归改为断言「更高优先级选择器 + 盒子重置」两条，⛔ 不再只断言 `content:none`。

## 1.30.57 — 2026-11-28（航次报告：状态去重、任务提炼要点、执航去色块）

用户令三条，都在报告页：

1. **状态只出现一次**：标题 badge 已有状态，胶囊里那枚「状态 xxx」删掉。
2. **任务与验收提炼成要点**：卡上的 `description` 常是 700+ 字一整段，照搬没人读。
   现在按句读与「：」切分、括号里的细节枚举不进要点，任务最多 6 点（每点 46 字），
   验收每条一点（放宽到 72 字，截太短会读成断句）。提炼逻辑抽成 `report_points()`，
   md 报告与 HTML 报告共用同一份，⛔ 不一个照搬一个提炼。
3. **执航不用色块**：`.cap.hi` 的状态色样式删除，执航胶囊与航次号同一种普通样式，
   颜色不抢状态 badge。

- 只做切分与截短，⛔ 不生成新内容、⛔ 不改写措辞——要点里每个字都来自卡上原文。
- `collect_state` 补出 `acceptance`，`report_data` 透传 `description`／`acceptance`。
- 回归：`test_report_shows_state_once`、`test_report_shows_task_content`（含提炼而非照搬、
  md 与 HTML 同源、执航无 `cap hi` 三条判据）。
## 1.30.59 — 2026-11-28（aurora-refit-p2 续跑：优雅降级落地＋自检回归）

依据本卡（`aurora-refit-p2`）续跑，A/B/C/D 四组机制在 HEAD 已落地，本轮补齐可发现性降级的执行点与回归样本：

- **C 组优雅降级执行点**：`aurora.py` 新增只读 `_optional_enhancements`，复用 `crew_harness.detect_harnesses()` 探测已知 CLI；有则 `crew assign` 启用自动识别与候选推荐，无则退回手填命令，`doctor` 记「增强未启用：缺 X」。⛔ 不把 CLI 在册说成模型可用，也不虚构 rich 渲染。
- **doctor 真只读**：原实现会 `mkdir .aurora` 并落探针，与卡及输出里的「只读」冲突；改为只查现有目录的 `os.access`，新库跑完目录仍为空。
- **自检回归**：新增维护员手记确定性变体／字数闸三条、优雅降级 doctor 人读与 `--json` 三条、doctor 零写入一条；稀疏 worktree 缺同级太玉洞体检器时，`verify-skill` 用例改走显式 `SKILL_AUDIT` 指到真体检器，⛔ 不拿假路径冒充通过。
- **自查**：`py_compile` 与 `goal_check` 绿（SKILL.md 500 行未破）；全量自检结果以本轮日志为准，⛔ 不预写 PASS。改动留 worktree 待人工签字，未提交。

## 1.30.56 — 2026-11-28（航道占位短锁：并发不再被压成串行）

- **问题**：61128SA（`aurora-refit-p2`）卡在 `parallel is actually concurrent`。实测两张卡
  的 trace 是 `start→end→start`，根本没重叠——根因有两层：
  1. `reserve_lane` 把 `RESERVATION_LOCK` 从占位一直攥到任务结束才放，第二个发船器
     在锁上排队，注释说「只护短读写」而实现锁住整个任务期；
  2. 并行器 `--jobs 2` 的总航道预算没传给子进程，子进程按本机高负载重探，`lanes_of`
     只给 1 条，把父已放行的第二张卡又拒掉。
- **改法**：`reserve_lane` 写完账立刻 `filelock.release`，返回记录而非锁句柄；`release_lane`
  自己短锁重入、只删自己那条。并行器用 `AURORA_LANE_BUDGET` 把父排批的总航道传给子进程，
  `aurora_capacity._lane_budget()` 优先用它，⛔ 不让子进程按同一台机器重算把并发压成串行。
- **实测**：两个 start 相差 0.08s、两个 end 几乎同时，`overlap=True`；总耗时 6.5s→3.4s；
  并发占位两条同时在账、释放后归零（无覆盖、无残留）。
- **回归**：新增 3 条（短锁源码判据／真并发占位／并发释放），隔离全量见下。

## 1.30.55 — 2026-11-28（船号权重接回洗牌袋，不再被均匀洗牌抹平）

- **问题**：1.30.54 的建卡洗牌对真实池做均匀 Fisher–Yates，把 1.30.3 定的概率
  （身份 33.33%／东十四 9.33%／其余各 1.59%）全部拉平。
- **改法**：`vessel_weights()` 把概率换成精确整数票额（900／252／43，共 2700），
  `_shuffle_bag()` 改为加权洗牌：每次抽取前先检查「抽完后剩余序列仍可无相邻重名」，
  因此不会走到末尾只剩同一种船而死循环，整轮票额精确兑现。
- **持久化**：`.aurora/vessel-shuffle.json` 升到 v2，存权重签名；权重或船池一变旧袋作废，
  ⛔ 不拿旧概率继续分新卡。
- **动画层同源**：GUI 翻页牌拿同一份 `vessel_weights`，`shuffledVesselBag` 用同一可行性检查。
- **性能**：`_vessel_identity()` 按环境变量缓存，GUI 1.8s 轮询不再反复起 git 子进程。
- **未改动的概率**：风物／异象／朔门／江心双塔／时代带仍是**确定性哈希掷骰**（同一张卡同一状态
  永远同一句），⛔ 不改成不可复现随机——那是显示层稳定性的前提。
- 实测：2700 票整轮精确、相邻与跨轮零重复、东十四 252 票；全套自检见下。

## 1.30.54 图标再补 — 2026-11-28（对齐 Orca 有效尺寸与光影）

- 实测本机 Orca `icon.icns`：512 画布内有效图形 430×430（约 84%）；旧 favicon 满幅 512，视觉上大一圈。
- favicon2 的 PNG 图标改为约 84% 有效区域、四周透明留白；加顶部柔光、底部轻阴影、接触阴影与内描边。
- 512／192／180／32px 全部重生成，GUI 六个图标路由 HTTP 200。

## 1.30.54 图标补记 — 2026-11-28（新 favicon 内化与 macOS 圆角）

- 使用用户指定的新原图，内化备份为 `assets/favicon-original-1457.jpg`；旧原图保留为
  `assets/favicon-original-previous-1457.jpg`，⛔ 不覆盖历史。
- 512／192／180／32px PNG 全部重新生成，圆角半径为边长 22.37%，RGBA 四角透明；
  主 `favicon.jpg` 保留 512px 方形 JPEG 正本，供现有 `/favicon.ico` 兼容路由使用。
- 六个图标路由实测 HTTP 200；PNG 像素级验证四角 alpha=0、中心 alpha=255。

## 1.30.54 — 2026-11-28（坏卡隔离／fallback 补盲／GUI 真源）

- **坏卡隔离**：`load_tasks` 逐张校验并标 `_card_error`；run 只拒坏卡本人，其它卡照常。
  `init` 仍显式拒坏卡，⛔ 把错误藏进库。61127LA 被另一张卡的 reviewer_models 字符串数组拖死，实证修复。
- **fallback 补盲**：卡内命令与当前水手同 harness 时也可走 crew fallback；旧版同 harness 反而跳过。
- **看门狗日志分型**：快照型缓冲 JSON 默认 30m、其它 10m；总预算耗尽与阶段超时分开记，⛔ 再报误导性的 `timeout 0s`。
- **GUI 真源**：per-task task.json 优先于索引，坏卡显示具体定义错误。
- **init 语义**：单卡更新保留未参与卡；多卡卡集仍按卡集替换。
- **自检隔离**：并发锁测试等真正 flock；隔离船员配置全量 396/396 PASS。

## 1.30.53 补记 — 2026-11-28（整库一张坏卡拖死所有 run）

61127LA 续跑 3 秒退出，报 `reviewer_models entries must be dicts`；GUI 仍显示 07:26 旧搁浅。
根因不是本卡，而是已交付的 `github-l4st-account-refit-p1` 把 reviewer_models 写成
`["host/宿主", "sx/auto"]` 字符串数组，`load_tasks` 校验整库时所有 run 一起被挡。
已把索引与 per-task 真源改成 `{provider, model}` 对象，整库 20 张加载通过；61127LA 已进入 implementing。

## 1.30.53 — 2026-11-28（水手自动探活、降级后后台复探与原席回切）

61127LA 两轮各 10 分钟零输出被看门狗终止、changes=0。旧探活只证明「能回一句」，
没有区分「通道不干活」与「进程有流式输出但执行失败」。

- 外部命令账本新增 `output_lines`：有输出但非零退出＝执行失败；真零输出才进通道降级链。
- 降级执行期间起后台线程复探原水手，⛔ 不阻塞当前降级席、不打断进行中的命令。
- 原水手复探成功后，下一轮自动回切原命令；未恢复则继续降级席。切换点只在两轮之间，
  事件 `sailor_recovery_ready`／`sailor_recovered` 落日志，⛔ 静默换席。
- 新增两条结构回归；`run_command` 实测有输出 lines=1、零输出超时 lines=0。
- `run --json` 是结束时一次性回执，缓冲静默窗口默认 1800s（普通流式命令仍 600s），
  ⛔ 再把「没吐 JSON」误当「没在干活」；可用 AURORA_SNAPSHOT_SILENCE_KILL 调整。

## 1.30.52 图标补记 — 2026-11-28（favicon 正本到位并分规格优化）

- 用户原图 1457×1457／2.6MB，备份为 `assets/favicon-original-1457.jpg`；主 favicon
  缩为 512×512／约 133KB，另产 32px PNG、180px Apple、192/512px PWA PNG。
- HTML 与 manifest 按用途引用真实尺寸；`/favicon.ico` 复用 JPEG 正本并按实际类型返回。
- 8870 实测六个图标路由全 200，尺寸与 Content-Type 正确，manifest 200。

## 1.30.52 再补 — 2026-11-28（固定 GUI 地址；网页应用元信息与 favicon 接口）

- 默认地址固定 `http://127.0.0.1:8870/`：同仓复用原实例；8870 被别仓／别程序占时
  明确报冲突并给关闭命令，⛔ 不再自动漂到 8871。显式 `--port` 仍保留，但地址变化由调用方负责。
- HTML 加 `application-name`／`theme-color`／Apple 网页应用元信息与 manifest；
  `start_url=/`、`display=standalone`，便于以后直接打包该地址。
- favicon 正本约定 `assets/favicon.jpg`，同时服务 `/favicon.jpg`、`/favicon.ico`、
  `/apple-touch-icon.png`。本次附件视觉助手读取失败且盘上无正本，故当前明确 404，
  ⛔ 不拿 floor.jpg 冒充；用户重发后落到该路径即生效。
- 8870 已重启验证：HTML 元信息／manifest 200／航次 20 张；favicon 缺图 404 为已知缺口。

## 1.30.52 补记 — 2026-11-28（aurora-refit-p1：四批优化整合落地；依本卡 acceptance）

同日并发写入已把版本推到 1.30.52（单卡 init 保留索引、GUI 按索引∪盘上）；本条补记 aurora-refit-p1 四组，⛔ 不另起版本号、不自动提交。

- **A 组（显示层／文档）**：诊断格式统一成「级别＋文件＋原样复现＋fix」并补故意坏样本（新判据 `diagnostic-format`，索引 25 条）；语气层补「只借口气与观察习惯、不搬船史术语、不加舞台提示」与正向的「看不见什么」；GUI 加只读的异象／风物出现记录（日期＋槽位＋触发状态）与 stuck 上次回溯；`resume` 最小权限与 handout 纪律、来源诚实对照句落卷；`forks close` 点名被放弃的那臂；探活失败给 `PROBE_FIX` 修法；新增只读 `aurora doctor`（四检各带 fix）；`--quiet` 首屏 1 行状态＋≤3 选项、细节进 FIRST_RUN.md；`crew show` 打印生效配置并 `redact_command` 抹凭据；harness 接入契约收敛到 `references/harness-contract.md`；`install-cli.sh` 与安装说明写明⛔ 不能 curl|sh。
- **B 组（worktree 回收）**：终态自动回收复用 `clean_task`（`committed` 保留分支，`stuck`／`ready_to_commit` ⛔ 不收），开关 `AURORA_NO_AUTOCLEAN`／crew.json 且 `status` 可见；体量闸只提示不删；`clean --all-clean` 先干跑、真收仍须交互终端；稀疏检出只认 allowed_paths（实测 280 MB → 6.4 MB），`worktree_full` 退回全量并记进 task.json；稀疏下脏判定用真 merge-base；孤儿登记只读第一步＋确认后 `--prune`。脏保护与「clean 只回收 worktree，⛔ 不删 evidence」一条未改。
- **C 组（维护员与降级）**：元性格下沉 `references/keeper-persona.md`（⛔ 不注入上下文、不进裁决）；`_keeper_note_raw` 每类 event 2–3 个确定性句式变体（task_id＋event＋index 哈希，⛔ 不用真随机），正文硬上限 40 字、超了回落短句；可发现性走核心零依赖＋增强 try-detect＋降级透明三层，缺依赖只在 doctor 记一行。
- **D 组（收卡口与库根）**：`init --file` 并入收卡守卫——已航卡保留 state／evidence／origin／worktree／branch，`--force` 仅限 pending，新卡仍铺 pending；`status` 列表对 pending 卡派生「未航／已航 N 轮·末停 X」（只读，⛔ 不回写 task.json、不进裁决）；没给 `--repo` 时从 cwd 向上找已有库、找到沿用并说明，新建库打印「新建库于 <路径>」，显式 `--repo` 语义不变。
- **体量与自查**：SKILL.md 500 行未破（新增一律下沉 references/）；`python3 -m py_compile` 全过；`gen_index.py --check` 判据索引同步；`selftest.py` **388/388 PASS**（含 D 组 init／status／库根三处回归样本）。

## 1.30.51 — 2026-11-28（默认船长＝宿主；旧卡失败后可由当前水手接管）

61127LA 实证：全局水手已换，卡内写死的旧豆包命令仍连续两次 `no_doubao_tab`／exit 2、
changes=0；旧代码的 build/test/goal 全绿不能当交付。两处修复：

- **默认船长＝当前宿主**：未配置时由 `crew.merge_card_crew` 补 `host_seat.py`，
  显式选角优先；未签字仍 abstain，⛔ 默认宿主不等于自动通过。setup 问话同口径。
- **旧卡实现器接管**：卡内命令与当前水手不同源时，不预探、不改卡；只有真 step 失败后
  才探当前水手，可用则接管一次并落日志／回执，⛔ 静默换席。fallback 链照旧。
- 船员真源是 `~/.config/aurora/crew.json`（仓内 `.aurora/crew.json` 只是旧备份）；
  本次已把真源恢复为水手 快照型/auto、大副 本地 CLI 席 云端模型档位、船长宿主。
- selftest 新增 3 条回归，**388/388 PASS**。

## 1.30.50 — 2026-11-28（GUI 地址稳定与「第二次启动不新开」；顺手修 /api/log 的 NameError）

借 DeskFleet 判据做的三修：GUI 地址稳定、第二次启动不新开一页、以及 `--stop` 收口。
顺手修一个 HEAD 里就有的真 bug：`_keeper_body` 的 result 分支写 `state = msg.split()[-1]`，
而 `msg` 从未定义 ⇒ NameError，整只 GUI 的 `/api/log` 500。正确字段是 `state`。

同版把 `no_channel` 阻断收窄：卡级豁免（`approval_policy=none`）或卡自带 `review_commands`
时不再被「通道全断」误杀——`no_channel` 只该拦真正真空的情形，不该废掉既有开关。

## 1.30.49 — 2026-11-28（船员 fallback 链；停因分两态；事件词表统一）

三条都在当天真卡上撞出来。

**一、`crew.py` 新增 `resolve_fallback`**：`crew.json` 里每个角色只有一个 command，
一个通道坏就整张卡死（当天实测 61127LA／61127MA 两张都这么死的，而活其实早干完了）。
`seat_pin` 是「别换席」，方向相反；本条补的是「换不了就换下一个」。

**二、停因分两态**：`step_fail_but_delivered`（交接单已在、活已交付，只差走闸门，
⛔ 别重跑实现器）与 `no_channel`（首选与全部 fallback 都探活失败，修通道而不是改代码）
分开报——两者修法完全不同。

**三、事件词表统一**：`EVENT_KIND_BY_STAGE` 的键写的是 `impl`，主循环传的是
`implement`／`fix`，映射 miss 返回 None 静默跳过 ⇒ 实现与修复两阶段的事件从没落进
`events.jsonl`；`panel`／`feedback` 又都塌成 `review`，账本上看不出区别。现在一对一桥接。

## 1.30.48 — 2026-11-28（谁开的 GUI 谁关：`aurora_view.py --stop`）

现场：`reap_stale_views` 只清「仓已不在」或「仓在临时目录」的，agent 打开的真实仓页面
一律不碰，一天下来 8870–8889 全被占满，下一个 `run` 找不到口。

规矩：agent 自己开的查看器，检阅完自己关（`--stop --repo`／`--stop --port N`／`--stop --all`）。
⛔ 不自动关（会打死用户正在看的页面），但必须留一条能关的路。

## 1.30.47 — 2026-11-28（`clean --task --dry-run` 是假干跑：它真删了 worktree）

CLI 分发 `clean` 时只把 `--force` 传下去，`--dry-run` 被静默丢掉，于是
`aurora clean --task X --dry-run` 走的是真收那条路。当天实测删掉一张 committed 卡
（分支已全合入 HEAD、worktree 干净，没丢东西，但「干跑会说谎」本身是事故级：
人拿干跑当安全检查，结果它替人做了决定）。

- `--dry-run` 一路传到 `clean_task(dry_run=...)`。
- 自检补五条：干跑返回 0、⛔ 不删目录、⛔ 不清指针；去掉 `--dry-run` 才真收、收完指针清空。
- 存量核对：`.aurora/worktrees` 下 6.4 MB 那张卡已按真收处理，分支
  `aurora/github-zojuta-lite-refit-p1` 保留（已全合入 HEAD）。

## 1.30.46 — 2026-11-28（收完目录，task.json 里的 worktree 指针要一起清掉）

`save_task(..., worktree=None)` 是「不覆盖」不是「清空」——它只在非 None 时写。于是 `clean_task`
收完目录，`task.json` 里仍留着指向已删路径的 `worktree`。库里积了 **12 张**这样的卡
（状态 `committed`，指针却指向不存在的目录），B 组回收完对账时才发现。

- `clean_task` 落盘前置 `record["worktree"] = None`，让指针跟着状态一起变。
- 自检补一条：`clean --task` 之后 `task.json.worktree` 必须是 `null`。
- 存量 12 张卡按同一口径手工清零（只改指针，⛔ 不动状态、不动 evidence）。
- 下游不受影响：`run_task` 里本来就是 `if not worktree: create_worktree(...)`，
  清掉指针之后 `run --resume` 会自动重建（且走稀疏检出）。

## 1.30.45 — 2026-11-28（改动为空 ≠ 没干活：回执分 external_changes／empty_changes）

航次 61127LD 的 `github-zojuta-lite-refit-p1` 撞出来的：它的 `allowed_paths` 全在 `--repo`
之外，worktree 里永远看不到改动，于是回执写 `changes: 0`，可卡已经是 `ready_to_commit`。
人看回执会以为活没干，实际活干在另一个仓里（7 文件 +111/−30）。

- worktree 无改动时先回落到 `allowed_paths` 反推出的目标仓：有活就记 `external_changes`，
  回执点名「改在 `<仓>`，N 个文件」。
- 两处都没改动才记 `empty_changes` 警告，提示「补 `commit_targets`，或确认这张卡还要不要」。
- ⛔ 不改裁决（`ready` 的合取一条没动），只让回执不再把「改在别的仓」说成「没改」。
- 自检补两条：空改动必须出 `empty_changes` 警告；外部仓有活必须出现 `external_changes`。

## 1.30.44 — 2026-11-28（拦下的改动不删，存进 quarantine；commit 路径七修）

两条都在真卡上撞出来的，改动都在「裁决之后的处置」，⛔ 不动任何一条裁决口径。

**一、违规改动存档（`scripts/quarantine.py`，199 行）**
水手改了 `protected_paths` 里的 `.github/workflows/check.yml`，宿主核后回退了。但那个改动本身
写得不错（把硬编码的 `114` 改成从 README 现读＋基线下限）。判据落成一句：**违规 ≠ 无价值**。
裁决照旧（不签、不提交、不进 worktree），但把被拦的内容存进 `evidence/quarantine/`，附一份
「做了什么、质量如何、有什么风险」，回执里仍记 `violations`。⛔ 不自动删除，也⛔ 不自动采纳。
自检补五条：存档真落地、源文件不被删、记录带质量一句话与恢复命令、有改动时留 diff、manifest 追加一行。

**二、commit 路径七修**
`allowed_paths` 全在 `--repo` 之外时，`changed_paths(worktree)` 恒为空，提交路径整条走不通；
另有三类噪声会被当成实现器的改动：引擎过程件（`loop.jsonl`／`loop.log`／`evidence/` 回执）、
macOS 与编辑器缓存、`changed_paths` 返回的相对路径与 `allowed_paths` 里写的绝对路径对不上。
修法：worktree 无改动时回落到目标仓的 git 根；过程件与缓存不进改动清单；路径比对两种写法
都试一次（只做字符串替换，不调 `realpath`）。⛔ 不是放宽白名单：逐路径的
`allowed_paths`／`protected_paths` 检查照旧。

## 1.30.43 — 2026-11-27（B4 稀疏检出一趟真活都没省到：绝对路径的卡全退回全量）

11-27 白天写进 `create_worktree` 的稀疏检出，生产上是空转。原因两条，都很安静：`_sparse_scope`
只取 `allowed_paths` 的**顶层目录**，而本库的卡几乎全写绝对路径
（`<库根>/skills/天明渡Aurora/scripts/aurora.py`），原版遇到 `"/"` 开头直接
`continue`，于是 scope 恒为空、每条都退回全量。实测当刻 7 个 worktree 全是 `not sparse`，
每个 274–280 MB，`.aurora` 1.9 GB；而仓里顶层目录只有 `skills` 一个（258 MB），
就算折成相对也只省 22 MB。光把绝对路径折成相对并不解决问题，得同时改「收到哪一层」。

修法两件一起改：

- **绝对路径按仓库根折成相对**，折不成的（仓外路径）才算猜不到，照旧退回全量。
- **收文件所在目录，不收仓根顶层目录**。cone 模式本来就会带上各级父目录的文件，
  所以 `skills/天明渡Aurora/scripts` 既保住了 SKILL.md／README，又把别的 skill 与 `_archive` 排除在外。
- 卡上声明的 `skills[].path` 一并进 scope（保守放大一档：implement 常要读同 skill 的 references／assets）。

实测同一张卡（`allowed_paths` 指向 `天明渡Aurora/scripts` 与 `references`）在真库里开 worktree：
**280 MB → 6.4 MB**，`git status` 仍干净，新写的文件脏保护仍看得见。`selftest.py` 补 7 条机械断言
（折绝对路径／只检目标子树／检完 status 干净／脏保护仍生效／仓外与空卡退回全量），自检 345/345。

⚠️ 存量 4 个干净 worktree 仍是全量（约 1.1 GB），`clean --all-clean` 的真收必须来自交互终端，
本轮没绕那道闸。另发现 `lescio-metrics-p0` 的 274 MB 目录在盘上、`task.json.worktree` 却是 `None`，
`clean` 看不见它；这条属于回收口径的缺口，本轮只报不改，等用户定处置。

**11-28 早补记（用户批准后回收）**：`.aurora` 1.9 GB → 290 MB。逐张走的，没绕 `--all-clean` 的
TTY 闸：committed 的卡用 `clean --task`；`stuck`／`ready_to_commit` 的卡只搬 worktree、状态照实写
（`clean --task` 会把非 committed 的卡写成 `cancelled`，那是假记录）；`lescio-metrics-p0` 的 738 行
未提交改动先提交到它自己的分支再收目录，分支留着。两处回收口径的缺口仍待议：
① `clean_task` 调 `save_task(..., worktree=None)` 时**不覆盖旧值**，收完指针悬空（本次手工清了 3 张）；
② `worktree_dirty_files` 把 `loop.jsonl`／`loop.log` 当未提交改动（`git status` 因 .gitignore 看不见），
会让干净的卡被判脏而收不掉。

## 1.30.42 — 2026-11-27（本地 CLI 席 席长提示只能直发 relay；手稿证据不许过白名单）

真发一张卡（`github-l4st-account-refit-p1`）时撞出的两处硬伤，都是「机制看起来很对、现场必死」那类：

- **本地 CLI 席 席的长提示通路只有一条是通的**：`本地 CLI 席 exec` 短提示（<30 字）15s 内回话，
  但 8k／26k 字符提示必在 60s 后撞 `BYOK provider … upstream error: 502 中转连不上 远端 provider 域名`
  或 `The run failed: BYOK provider …`，重试三次也回不来；**同一段 36k 字符提示直发
  `:8994` 桥的 `/messages`（Anthropic 形状）只用 4.6s**，响应里还带 `model: 云端模型档位`。
  结论落进代码：`ask_本地 CLI 席()` 默认直发 relay（两次重试 + 明码等待行），relay 连不上且提示 ≤4000
  字符才退回 CLI；`--probe` 因此能拿到真模型身份（CLI 时代的 `landing_unverifiable` 保留在兜底分支）。
  ⛔ 长提示退回 CLI 等于明知会 502 还硬等。
- **「证据瘦身白名单」不许套到手写证据上**：`--evidence auto` 里那套 keep_words 过滤是给
  `ledger.jsonl`／日志去噪的。宿主席写的 `host-notes.md` 是散句（「NOTICE 次行：Copyright (c) 2026 …」），
  一个白名单词都不含 ⇒ 整段被滤掉，评审连吃两轮「证据未提供 LICENSE/NOTICE 正文及提交身份」。
  改成：`evidence/*.md` 里除固定产物（`result.md` 等）外一律**原文追加**、先于过滤后的账本进提示。
- **12k 预算回退**：为 本地 CLI 席 缩提示曾经缩到 12000 字符，结果被评审席正当反问「证据被截断」
  ⇒ 缩预算治不了通路问题，只会把票打回 abstain。relay 既然 36k 都 4.6s，就回到 26000。

自检 338/338 全绿（本轮不改判目语义，只补桥的派发路径）。

## 1.30.41 — 2026-11-27（船长＝宿主、大副＝本地 CLI 席 M3、水手＝GUI 通道 GUI：三席都能落档）

船长令换三席，三席各自撞出一条机制缺口，逐条落成代码与判据：

- **宿主席**（新件 `scripts/host_seat.py`）：「船长＝宿主」不是一句口号，落地只有一种诚实的写法——
  命令**只递票、不判票**。读 `.aurora/tasks/<id>/evidence/host-verdict.json`（宿主签的 pass/fail），
  没有签字就投 `abstain` 并打印签字命令；`reviewer_id` 对不上也投 `abstain`（那是「同源自评」的变体）。
  探活走 `--probe` 打 `__AUR_LANDING__`，`_harness_of` 判成 `bridge` ⇒ 与评审桥同一套落档路径。
  ⛔ 不替人判：机器判 pass 就等于把唯一通过权交回给模型。
- **本地 CLI 席 复用解禁**（`crew.py`／`review_bridge.py`）：以前 `本地 CLI 席` 是硬判「401 派不动」。实测：
  本地 CLI 席 自己没登录，直连 `<provider>/*` 恒 401；把它配成 custom provider
  （`custom_provider:provider-255348` → 本机 OAuth 桥 `http://127.0.0.1:8994/mavis/api/v1/llm/v1`，
  吃 云端模型 Code App 的额度）并用 **node@26** 跑，`本地 CLI 席 exec --model …/云端模型档位` 真能派活
  （node22/24 的 better-sqlite3 ABI 对不上）。评审桥新增 `--provider 本地 CLI 席`：走 argv 传提示，
  ⛔ 不经 shell（`$` 与引号会被切坏）；探活时**model 留空**——本地 CLI 席 回执不带模型身份，
  拿命令里的 `--model` 顶账就是 §2.384 的假阳性。
- **「核不到」单列一态**（`crew.probe`）：`landing_unverifiable` 以前仍被算进 `hard_fail`，
  于是界面打 ✗、探活退 1，与 references/crew.md 的三态表（放行并记账）自相矛盾。
  现在 `ok=None` + `unverifiable`，summary 单列「… 核不到落档 N 席（发船不拦，已记账）」。
- **水手席**（新件 `scripts/gui_seat.py`）：GUI 通道 只有 GUI 入口，真活只能宿主用 computer use
  驱动、宿主落盘。该命令显式声明 `AUR_GUI=1`（探活记「待核」），被当实现器调用时**立刻退 3**
  并说明「要发船请把卡写成 `implementer: host`」——⛔ 不静默退 0 让回执写「改动 0 个文件」再一路绿灯。
- 自检 329 → **338 全绿**：宿主席三态（未签/已签/归属不符）、GUI 水手探活留空、退 3 语义、
  本地 CLI 席 判目、桥的 provider 选择表。

## 1.30.40 — 2026-11-27（两张卡都能被监督了吗：命令先编译、路径出仓要说清）

起因是一张卡（改另一个仓的判据仓）连着撞了两处，都不是「实现难不难」，而是「这张卡能不能被监督」：

- **卡内命令先编译**（`card_command_syntax_error`，拒，exit 4）：卡自带的 `test_command` 是个
  `python3 -c` 列表推导，括号从生下来就配不上。跑到测试阶段必红，而失败正文全是命令原文——
  **红的是语法，读起来却像实现坏了**；一张只会因为语法红一次的卡，值不上一整轮模型钱。
  预检现在把卡内每条命令里能机械取出的 `python -c` 代码 `compile()` 一遍（只编译、不执行，
  取不出代码形态的一律跳过：heredoc 与 `sh -c` 拼出来的东西这条闸管不了，写在脸上）。
- **路径出仓要说清**（`allowed_paths_outside_repo`，警告，不拦）：那张卡改的是 `--repo` 之外的
  另一个目录，于是 worktree 永远是空的——回执写「改动 0 个文件（无）」，指纹是空集的 sha256。
  也就是说「只改了允许路径」与「被测指纹」两类证据对它**全瞎**，而 `build`/`test`/`goal_check`
  读绝对路径照样真验。⛔ 不拦（跨仓的卡确实存在），⛔ 也不假装监督得到：发船前把不覆盖哪几类证据
  说清，卡上自己写「本卡由 build/test/评审裁决」。
- 两个助手函数裸露可测：`card_command_syntax_issues(task)`／`paths_outside_repo(repo, paths)`；
  `preflight_refusals(task, repo=None)` 多一个可选 `repo`（不传就不查出仓，旧调用点不受影响）。
- 新文档段落 [card-fields.md](references/card-fields.md) §发船前预检：把「拒 7 条／警告 10 条」
  连码带一句话列全，省得每次翻代码。
- 自检 325 → 329 全绿（编不过要拒／编得过不误判／出仓要警告且不拦／仓内相对路径不算出仓）。

## 1.30.39 — 2026-11-28（派单三轴：额度／席位／账，默认全开、卡上无需声明）

起因：magpie 的路由轴里有一件天明渡缺的东西——**额度寿命**。`routing=pace`（剩余 ÷ 到重置小时数）、
`stays=session`（整会话绑一席）、`gateway-key limit --cost`（钱以网关计数为准）三条，正好对应
1.30.16 排批只看本机、每轮可能换席、软账靠自报这三个空档。本轮把三条各落一层，⛔ 不引 magpie 做依赖。

- **额度轴**（新件 `scripts/quota.py`＋`aurora_capacity.plan(quota=…)`）：pace＝剩余÷到重置小时数，
  同层里分高的先发；缺一半数据的条目直接丢（⛔ 不拿 0 小时算成无限大）。
  数据三级：`AURORA_QUOTA_JSON` → `magpie accounts --json` → 缺席。缺席时计划栏印一句
  「额度轴缺席……序同 1.30.16」，⛔ 不静默、⛔ 不编一个默认分。
- **席位粘性**（`seat_pin`，默认 true）：第 2 轮起的修复沿用实现席，⛔ 不因 `fix_command` 写了别家就悄悄换人；
  真换席落 `seat_pinned` 事件（pinned／dropped）。账本每条阶段记录添 `seat` 字段（读不到是 null）。
- **账轴**（`cost_mode=gateway` + `gateway_key`）：每轮先读网关 `cost` 与软账**取大**；
  读不到记 `cost_source=ledger_fallback` 并写原因，本轮仍按软账判（⛔ 不填 0：没读到≠没花钱）。
- **新文档 `references/dispatch-axis.md`**：三轴各自的默认值、判据、降级路径；SKILL.md 仍 500 行，只改指针。
- 自检新增四条：pace 算法与半数据丢弃、有分先发／无分序不动、`seat_of` 读得出且读不到给 None、
  `gateway_cost(None)` 必须带原因。

## 1.30.38 — 2026-11-28（豆包席打穿：`$` 硬雷、云→本地一句话、网页 harness 兜底范式）

- **定位并修掉「实现器秒挂」的真因**：`cli-anything-doubao` 报
  `'utf-8' codec can't encode characters in position 996-997: surrogates not allowed`，
  不是模型没回话——`fill_js()` 前缀 980 字，996 正好落在提示词第 16 字；
  提示词里 `（$PWD`、`$AURORA_TASK_ID` 这类变量经 `/bin/sh -c` 展开时把紧邻的多字节字符切坏，
  CLI 收到孤立代理码位、写 JS 时当场炸。取证链：argv 列表调=正常、`sh -c` 调=秒挂、
  `CLI_DEBUG` 堆栈指到 `doubao_backend._run` 的 `fh.write(js)`、探针量出 4 个代理位。
  ⇒ 六张卡的 `implement_command` 一律改字面值（绝对 worktree 路径 + 卡号写死）。
- **新增预检 `implement_command_shell_var`**：命令里出现 `$` 就报，附修复法。
- **`doubao_no_local_computer` 改口径**：按作者口径补上「先开『云电脑』、再明写『切到本地电脑，然后…』
  触发云→本地自动切换」这条唯一门道；同时钉死实测结论——**切换生效后工作档 agent 一轮只回一句规划
  （「已落到本地电脑。现在读取任务定义并进入 worktree。」）、不落盘**，三张卡复验 worktree 零 diff。
- **界面告警条新增一条**：豆包席「进『本地电脑』要靠一句话，且不落盘」。
- **新文档 `references/web-harness-fallback.md`**：把这次探索收成同类网页/客户端 harness 的通用范式
  （三条判据、兜底四件套、能出让/不能让的活、换新 harness 的验证顺序）；`doubao-mode.md` 补
  §六·补（云→本地门道）与 §六·补二（`$` 硬雷）。SKILL.md 保持 500 行硬限，只改指针。
- **CLI 侧顺手加固**：`emit()` 出口剔掉落单代理字符，避免一整条答录因一个坏码位全丢
  （⛔ 不改页面取文逻辑，只堵打印/序列化这一跳）。
- 自检新增三条用例（`doubao_no_local_computer`、`implement_command_shell_var`、本地电脑告警条）。

## 1.30.37 — 2026-11-27（航卡 skills-disk-reclaim-p1 落账：五库可再生缓存治理）

- **本条是航次落账，非天明渡代码改动**：依据航卡 `skills-disk-reclaim-p1`，来雪亭／罗蛇／fbs_bookwriter／animal-print／motion-web 五库各落一份零依赖只读缓存盘点器（来雪亭 `scripts/cache-report.py`，罗蛇 `tools/cache_report.py`，余三库 scripts/ 下），种类/路径/体积/可再生证据/回收风险从盘上现算；fbs_bookwriter、animal-print 补 skill 级 `.gitignore`（来雪亭/罗蛇/motion-web 已有，根级兜底核对过）。
- **三席调研留证**：来雪亭 `internal-reviews/20261127-disk-reclaim-三席调研与落地.md`，水手／船长／大副各自独立核证 GitHub 参照（每目标 ≥1 同类＋1 非同类同构），出处 URL 只留内部件。
- **红线守住**：⛔ 资产与真值（assets/examples/references/judgments/results）一件未动；⛔ 盘点器无删除代码，回收口只作建议、人确认后执行；⛔ 不自动提交，改动留工作区待签字。根级 `.aurora` worktree 回收仍归 `aurora-refit-p1` 卡，本条不重复承接。

## 1.30.36 — 2026-11-27（停船就说停船；底图压暗整条退场）

- **停船文案**：停船等接手时那行原先写「静默 0s（船在走，日志未落盘）」——船其实停了，读数件说了与状态相反的话。改「船已停，等接手；日志不再落盘」；在航且静默 >45s 仍写「静默 Ns（船在走…）」。`#idleN` 空壳 span 退场，整句由 `#idleTxt` 承载。
- **底图压暗**：1.30.13 为防内化后的真图压正文加的 `#still,#live{filter:…}`，1.30.34 已从 .60/.65 提到 .84/.80；用户看后说「全去了压暗似乎也可以」——整条规则删除，不挂 `filter:none` 的死壳。正文全在卡片玻璃底里（桌面 rgba(7,11,17,.52–.60)，窄屏 .92–.95），1363 实测可读。

## 1.30.35 — 2026-11-27（「静默」行单真源；修窄屏容器闪跳）

用户手机截图（375）两张只差一行「… 静默 0s（船在走，日志未落盘）」，下面的卡整排错位。根因：这一行有两处写入——轮询 `renderStats` 说「stuck 且 waiting_on 就显」，秒针说「非 running 就隐」；这张卡正是 stuck，于是 1s 隐、1.8s 显。窄屏 `#stream{flex:0 0 auto}` 按内容定高，一行文字直接改日志卡高度，下面的卡全跟着跳。

改：收成 `paintIdle()` 一处——停船等接手（stuck＋waiting_on）常驻、读数 0；在航且静默 >45s 才显、读秒；其余隐。轮询换卡后与秒针都只调它。375 实测 15 个样本卡高恒 510px、行恒显。自检 33→34。

## 1.30.34 — 2026-11-27（卡头「气象／原文」互不串写；底图提亮）

- **两个「原文」**（1.30.33 回归）：手记切换用 `$('logmode').querySelector('button')` 取卡头第一枚按钮——「气象」插到它前面后，「手记／原文」文案被写到「气象」头上。改为 `button[data-m]`，自检钉死。
- **底图过暗**：1.30.13 为防内化后的真图压正文，`#still,#live` 压到 `brightness(.60) saturate(.65)`，用户看 1.30.33 觉「动效被压得过暗」。提回 `.84/.80`：正文全在卡片玻璃底里（`rgba(7,11,17,.52–.60)`），亮回来不伤读数；⛔ 仍不到 1。

## 1.30.33 — 2026-11-27（气象开关进卡头；锚点芯片成一条右边）

用户截图：气象栏展开态里 `lat=29.5` 孤悬行中，「收起」被顶到极右、与锚点芯片同列同字号，读成又一枚芯片。根因：开关 `.vg` 寄生在星位行末尾靠 `margin-left:auto` 靠右，而锚点 `.a` 也是 auto 边距——一行两处 auto 把空档劈成两半。

改：开关挪进卡头 `#logmode`，成为与「原文」并排的「气象」胶囊（展开时 `.on` 点亮，`aria-expanded` 跟随），两种状态位置不变；气象栏整块仍可点、可键盘开合，`.on`/title 只认卡头一处真源；删 `#voice .vg`、`#voice:hover .vg` 两条规则与行尾追加逻辑。五枚锚点芯片现靠右成一条边（1363 宽：833–929px 左缘，右缘对齐）；375 下胶囊随 `#logmode` 换行落在卡头第二行，不溢出。

## 1.30.32 — 2026-11-27（成本读数挪进顶卡；未知不画成 0）

用户问 `#strip` 末尾「0 / 3」是什么、该不该并走。查：它是「已花 / 上限」（`cost_measured / cost_ceiling`），但两点不对——
- **归属错位**：strip 其余各段（执航／航次／时钟／耗时）是会话级，`cost_ceiling` 是卡字段、`cost_measured` 是这张卡的回执，属当前航次；且没名没姓（执航、航次有 `.k` 小标，它没有）。
- **假零**：回执 `cost_measured=0.0, cost_source="unknown"`——没有按调用回报用量的来源，显示层却画成 0，违反 SKILL 规则 16「未知成本不伪装成零」与并行器 D1。页面只防了 `null`，没防「0.0＋来源未知」。

改：从 `#strip` 删掉成本段；顶卡 `#stats` 2×2 → 三列，第五格「成本」横跨两列（一格放不下「未读数 / 8」，读数件 ⛔ 不被省略号裁）；只有 `cost_source=caller` 才显数字，否则显「未读数 / 上限」、色退一档，悬停给来源与上限语义。自检 32→33。

## 1.30.31 — 2026-11-27（开船静默治理：心跳给硬数据、静默 10 分钟判死；并入并行线的收尾维护）

**起因**：`aurora-refit-p1` 首航（crew 水手 快照型 `deepseek-v4.1-flash`）跑成 stuck／1948s：30 分钟零文件改动、日志里只有氛围句，人分不出「在慢」还是「死了」，最后只能等 `timeout_seconds=1800` 收场；收场后卡上的 `test_command` 又空跑 10 分钟自检。用户令：开船不允许十几分钟无日志，时间颗粒度要压小，要能判死而不是干等。

- 心跳（`_heartbeat`）改先给账：每 30s 一行 `⏳ <stage> 已等 3m20s / 上限 30m（子进程静默 1m05s，已回显 N 行）`，氛围句降为每 4 条 1 条；每 5 条经 `log()` 落 `loop.log` 供 GUI 读。新增 `_human_dur()`（45s／3m20s／1h02m）。
- 静默看门狗：`run_command()` 等子进程改 0.5s 轮询，`AURORA_SILENCE_KILL`（默认 600s，≤0 关）内一个字不吐即收工——先 SIGTERM 进程组、0.6s 宽限、再 SIGKILL；返回 `silence_timeout`／`silenced_seconds`，输出头 `silence_timeout: 子进程 Ns 没吐一个字…⛔ 静默≠慢`，并记账；`state_ref` 增 `started/timeout/lines`。
- 踩坑：心跳线程原先回写 `state_ref["last"]`，导致「静默」永远等于上一个 tick、看门狗永不触发。改为局部 `last_beat_idle` 控节奏，不碰 `last`。
- 水手席强制细化颗粒：prompt（全局 `crew.json` 与六张卡 `implement_command`，含 `cards/*.md` 与 `.aurora/tasks.json` 索引）加「每 2–3 分钟必须打一行 `PROGRESS：…`，先落盘再继续；连续静默超 10 分钟引擎判死」。
- 席位探活的三态口径：GUI 席（`doubao_gui`）只能由宿主读界面标签，`probe_role()` 改给 `ok=None`＋`pending_host`，不再与真失败一起涂红；`probe()` 结论只按 `ok is False` 判，新增 `pending_host`／`hard_fail`；新增 `crew landing --role <角色> (--file|--text)` 认读回里 `__AUR_LANDING__{"provider":…,"model":…}` 落档，`_model_ok()` 归一空格／连字符／`·`（`Kimi Pro`≈`kimi-pro`，`flash`≠`pro`）；修 `PROBE_FIX` 指向真存在的 `crew landing`。
- 并入并行线未提交的维护面：真值库根定位与 `init`、`doctor`、worktree 登记／`autoclean`／`clean`／`clean-orphans`、`occurrence_record`／`voyage_history`、`status_all` 静默首屏、`forks close` 点名被放弃的臂、`keeper` 旁白取正文、1.30.30 弹窗路由的 `_keeper_body` 末句 `return msg`（NameError 断连的真凶）改 `return ""`。
- 自检 314→315（新增「静默水手被提前判死，用不到总超时」；老心跳用例改校验硬数据三项）。全绿 315/315。

## 1.30.30 — 2026-11-27（横幅改页内弹窗；标签条换胶囊壳并只平铺未完航次）

**排障**：用户报「点击横幅跳 report/aurora-refit-p1 失效」。路由本身无恙；`/report/<id>` 与 `/api/log` 都死在并行线未提交的 `_keeper_body` 末句 `return msg`（函数签名是 `(rec, seed, index)`，无 `msg`，每请求 NameError 断连）。调用方 `_keeper_note_raw` 已按「正文为空回退原文」写好，故改为 `return ""`。**此行落在并行线未提交的函数体内，随其提交入库；本条只记事实。**

- 横幅：⛔ 不再 `window.open` 新标签页，改页内 `<dialog id=report>`＋iframe 承载服务端整页报告（⛔ 不抓回注入，两套样式会打架）；Esc／×／点遮罩可关，关即清空 iframe；条上留「md」「新开页」给 agent 与存档；老浏览器无 `showModal` 时回退新开页。`role=link`→`button`，可键盘开。全局 `*{margin:0}` 会清掉 dialog 的居中，`#report{margin:auto}` 补回。
- 标签条：壳与 `#strip` 同一个 `.card` 胶囊（`class="tabrail card"`，999px 圆角），标签为胶囊里的胶囊，选中项描一圈状态色，弃「浏览器标签页底边」形。
- 增长逻辑：只平铺未完的（rank ≤ 3：在航／待命／靠泊／搁浅）＋当前选中；已入港／停航收成末尾「已收 N ▾」，点开在本条内换行列出（`.tabrail.open`），计数常驻——⛔ 不是 1.30.12 否掉的「入口藏进下拉」；横向滚动只在未完项自己溢出时兜底。现状 16 趟 → 默认 3 个标签＋「已收 13 ▾」。
- 自检 30→32。

## 1.30.29 — 2026-11-27（航况卡：九项一个网格、一种语法）

用户看 1.30.28：卡内「左三行票＋竖线＋右六芯片」是两套语法；「验收票 — 0 / 0」双重否定；「航迹 · 0 / 2 趟」标签里塞计数；「尝试 0 / 2」与「航迹 0 / 2」读起来一模一样。
- 改成一个三列网格（`.cond-body`，`#votes/#evid` 作 `display:contents` 分组容器），九项统一「名 · 方块 · 计数」：第一行验收票／评审票／航迹，后两行构建…指纹；竖线 `.cond-rule` 退场。
- 票 m＝0 只显「—」，不再叠「0 / 0」；航迹标签只留「航迹」，计数靠右，与票同格。
- 「尝试」行退场：与航迹同出一份 `attempts`（aurora_view 230／251 行），顶卡「轮次」也已说过。
- 删后置旧规则 `.cond-body .chip{padding:.28em .5em;font-size:.74em}`（它把芯片压到 6.98px，票 9.43px，同一卡内两种字号）；删窄屏分支里已无使用者的 `.cond-body{grid-template-columns:1fr}` 与 `.cond-rule`。
- 1363：卡高 143→97，三列各 103px，无溢出；375：无溢出。

## 1.30.28 — 2026-11-27（票与尝试改方块，进度条退场）

用户看 1.30.27：验收票／评审票／尝试和航迹一样是「n / m」的离散计数，进度条暗示连续比例，不对。
- 三行改成与航迹同一种方块：票＝绿块为通过、虚框为其余；尝试＝中性实块为已用，⛔ 不染绿（用掉不等于通过）；计数靠右。
- m＝0 显「—」；m>10 只留数字不画方块（⛔ 画一半的方块等于说谎）。
- 删进度条 CSS（`.bar*`）与只有它在用的三个令牌 `--bar-track / --bar-fill / --bar-fill-gloss`，不留死令牌。

## 1.30.27 — 2026-11-27（航况六项靠左紧排）

用户看 1.30.26：六项左右间距过宽。原因是 `justify-content:space-between` 把三列撑到 179px 两端，列距比字还宽，读成三堆。
改 `justify-content:start`、列距 1.1em→.8em；1363 下三项起点 1146/1183/1219（原 1146/1223/1299）。

## 1.30.26 — 2026-11-27（芯片去冗余符号、两行三列；航况展开整个删掉）

用户看 1.30.25 的图：「越界 ✓」的 ✓ 是冗余——前面的色块已经把三态说完了；航况的展开／收起没新增任何信息。

- 芯片去掉 ✓／✕／— 字符（重复编码），只剩色块＋名；三态文字仍在 title 与 aria-label。
- 航况卡头的「展开／收起」整个删除：展开态只是同样六项套回盒子，零信息增益（配套判据库 §2.141）。`.sec` 不再是按钮，`#evid.expanded` 规则全删。
- 六项固定两行三列（`grid repeat(3,max-content)`），⛔ 不随宽度折成「五行＋孤一个」。
- 航迹空趟的占位槽数补齐到 max（原先只画 1 个，读数不准）。

自检 30 条（航况用例改写为「无符号、无开关、两行三列」）。

## 1.30.25 — 2026-11-27（一屏一览：默认只露当下要判的，其余收进看得见的入口）

用户看 1363×780 的本子：旁白五行、两条告警、右栏四卡要滚，「用户不需要知道的东西都摆出来了」。
按浮龟「删句测试」做减法，配套判据库 §2.45（上游有字段≠下游要显示）、§2.141（信息增益÷代价）、§2.312（色分档比文字好判）作判据。
⛔ 收起不等于变淡；⛔ 读数件不许被裁；⛔ 不删信息——每处收起都有入口（点卡头／点行／悬停）。

量：voice 108→45px、告警 2 条 98px→1 条 46px、船员 283→120px、航况 173→143px；右栏 694 内容需滚→576/576 不滚。

- 气象栏（`#voice`）默认只显船位与星位，锚点隐；「展开气象」贴在星位行尾（`.vg`），`role=button`＋`aria-expanded`＋键盘可开。展开后全行与锚点回来。
- 告警同前缀（`title.split(' · ')[0]`）并一条，其余正文进 `.ds` 与 title；展开按钮只在真溢出时出现（沿用 1.30.10）。
- 航况芯片：默认收成一行「名 ✓/✕/—」读数（`#evid` flex wrap，⛔ 不画盒子——六个空盒读不出含义）；点卡头 `.expanded` 回两列六格。
- 船员一席一行：名 · 模型 · 探活三态字；职责／备注／探活句进 title。`.crew .seat` 三列 `auto 1fr auto`。
- 日志卡头删 `[loop + status]` 源标；双按钮收成一枚（手记 ⇄ 原文）。手记态隐维护员撰稿行（旁白已在气象栏，逐条重打是重复）；原文态全显；`rawLog` 不动。
- 航迹空趟行独占一行（`flex:0 0 100%`）⛔ 不裁；「一趟还没跑」说明进 title，空槽照常占位。

取证：`/tmp/od/final_1363.png`（build `efa6c2c7`）、`t_open.png`（三处展开态）、`t_375.png`（单列）。自检 24→30 条。8870 已重启。

## 1.30.24 — 2026-11-27（动效降档不再是一次性棘轮）

刷新后用户报「动效暂停了」。借 ego lite 读到 `localStorage['aurora.fx.v1'] = 'still'`：档位被永久钉在「关」。

来路是三道叠加：

1. **降档写的是裸字符串，且永不过期**。一次卡顿就把它写死，之后机器再快、窗口再宽都升不回来。
2. **判据把被节流的帧当证据**。后台标签、失焦窗口、切到别的 app 时 rAF 被节流，帧间隔动辄几十上百毫秒，
   `judge()` 照单全收，直接降到底。
3. **舞台塌成半屏那阵**（1.30.23 修的）也让画面一卡一卡，等于又喂了一次假证据。

改法：

- 记录改 `档位|毫秒时间戳`，`FXTTL=10min`；**旧裸格式一概不认**，打开即自愈。
- `judge()` 只在 `!document.hidden && document.hasFocus()` 时生效，且单帧间隔 `>200ms` 直接丢弃样本（不是「这块屏跑不动」）。
- 加**回档探针**：降过档就每 30s 试着升一档，被降回来则退避 3 分钟（`lastDemote`）。⛔ 只降不升的棘轮不再成立。
- 手动口径不变：`?fx=60|30|off` 硬指档位且不落盘，`?reduce=1` 与系统「减少动态效果」仍直接到「关」。

实测（ego lite 1374×791，dpr 2.2）：清掉旧记录后两帧截图字节不同（动效在跑），`localStorage` 无写入；
失焦状态下 `document.hasFocus()=false` 也不产生降档写入。

回归：`selftest_view.py` 23 → 24（新增「降档不是棘轮」：时限、旧格式不认、焦点门、回档探针、禁裸写回）。

## 1.30.23 — 2026-11-27（舞台钉成 fixed：换浏览器就塌成半屏的真因）

借 ego lite（用户实际在看的浏览器）实测，量到一条桌面 Chrome 复现不出的差异：

| | 视口 | `#stage` 高 |
|---|---|---|
| Chrome（CDP）1363×780 | 780 | 780（撑满） |
| ego lite 1374×791 | 791 | **395**（下半屏整片黑） |

根因：`#stage{height:100%}` 挂在一个 `body{display:grid;place-items:center}` 的 **auto 行**上。
百分比高度对 auto 行没有确定基准——Chrome 会退让成「填满」，ego lite 则按内容高结算，
于是舞台只到内容高度的一半，`#ui{position:absolute;inset:0}` 全挤在里面，右栏卡片与日志一起被压扁。
同一条规则在两个 Chromium 分支上给出两种结果，正是「我这里好好的、你那边一塌糊涂」的典型。

修法：`#stage` 改 `position:fixed;inset:0`——直接对 视口 结算，与祖先盒模型无关。
⛔ 不用 `height:100vh` 兜：移动端工具栏伸缩时 vh 会骗人，fixed 没有这个问题；窄屏分支原有的
`#stage{position:static;min-height:100vh}` 仍在后面覆盖，滚动不受影响。

实测（ego lite 1374×791）：`#stage` 0,0→1375,791，侧栏 993→1351、卡 74/84/174/322 全等于 `scrollHeight`，
侧栏 533 可视 / 694 内容（自滚），`documentElement.scrollWidth==clientWidth==1374`（无横向溢出）。

> 顺带排除一条假线索：ego 的截图接口只覆盖到 1249/1374 宽（插入 `right:0` 品红条不入镜），
> 所以截图里「右栏被切」是**截图裁剪**，不是布局溢出；量 `scrollWidth` 才是准的。

回归：`selftest_view.py` 22 → 23（新增「舞台不靠祖先高度链撑高」）。

## 1.30.22 — 2026-11-27（页面按构建指纹自愈重载；?probe=1 给出视口读数）

**真因不在 CSS，在文档。** 1.30.19／1.30.20／1.30.21 三次改动都只换服务端吐出的 HTML，
而页面上那个标签页是早先载入的旧文档：它只轮询 `/api/state`，从不重取文档。所以无论改什么、重启几次，
屏上都是 1.30.18 的那份两栏——「怎么调都被锁在宽屏」就是这么来的。
（服务端本就发了 `Cache-Control: no-store`，问题不是缓存，是**没有导航**。）

1. **构建指纹 + 自愈重载**：服务端按 `HTML` 现算 `BUILD = sha1(HTML)[:8]`，随页面下发（`__BUILD__` 占位），
   并新增 `GET /api/ver → {"build": …}`。页面每 10s 对表一次，指纹变了就 `location.reload()`；
   30s 防抖，⛔ 不会因指纹回退打转。
2. **探针（仅 `?probe=1`）**：左下角一行读数 `build · 视口 · dpr · 布局（单列/两栏）· zoom`，
   用来一眼分清「页面旧了」还是「布局真错」。⛔ 常驻读数不进生产界面；判单列读 `#ui` 的 `display`，
   ⛔ 读 `gridTemplateColumns`（flex 下它仍保留旧值，实测会误报两栏）。

验证：1064×420 探针读 `build 4271a5c3 · 1064×420 · dpr 1 · 单列`，页面为纵向单列、文档可滚；
桩掉 `/api/ver` 返回假指纹后 13s 内实测 `reloaded`。

回归：`selftest_view.py` 21 → 22（新增「指纹变了要自载」，含「探针只在带参数时出现」与「读 display」两条断言）。

## 1.30.21 — 2026-11-27（窄屏判定加高度条件：宽而矮的窗口不再被挤进四行栅格）

上一版只按宽度判窄，撞上了最常见的真实窗口——**宽而矮**（1064×420 那类：笔记本上半屏、分屏、浮窗）。
宽度过了 960 就被放进两栏，四行栅格（横幅/告警/标签/正文）一分，日志卡与侧栏各只剩两百来像素，
正文挤成一团，看着就像「被锁在宽屏、怎么调都不变」。

1. 单列分支的条件从 `(max-width:959px)` 改成 `(max-width:959px), (max-height:619px)`——
   宽度不够**或**高度不够都走「一屏底片 + 一列流淌」。1064×420 实测 `#ui` 转 flex 纵向、文档高 1482 可滚，
   日志卡与侧栏各拿满宽，不再互相挤压。
2. 动效封顶同步看高度：`capTier()` 由 `w<960` 改为 `(w<960||h<620)`，矮窗口直接停到 still，
   ⛔ 不再让一个 400px 高的 canvas 白烧满档水面。
3. 正常笔记本不受影响：1440×900、1512×982、1064×880 仍是两栏，卡片高度与 `scrollHeight` 全等。

顺带把外发体检里 7 处 shipped 分派措辞（原词为「派」＋「单」）统一改写（`CHANGELOG` ×3、`judgments/auto-serial.md` ×2、
`references/judgments.md`、`references/parallel.md`），措辞不变、语义不变；`cards/` 下未跟踪的运行时卡不动。

回归：`selftest_view.py` 20 → 21（新增「宽而矮窗口走单列」，窄屏用例的断言改指新条件，
`test_laptop_stacks_and_side_cards_never_squeeze` 更名为 `test_laptop_keeps_two_columns_and_side_cards_never_squeeze`）。

## 1.30.20 — 2026-11-27（单列门槛退回 960：1600 是错判）

1.30.19 把单列门槛从 960 抬到 1600，是想让笔记本别再看到「被压扁的右栏」。实看下来判窄过宽——
1280–1512 的笔记本本来是两栏的料，被整页折成一列，日志和卡片各占半屏，反而更难扫读。
于是退回 `@media (max-width:959px)`：笔记本（含 1512×982、1440×900）回到两栏，单列只留给真窄屏。

真正让右栏读不下去的是卡片被 flex 压扁（已由 `#side>*{flex:0 0 auto}` 治掉），不是栏数，这条保留。
实测：1440×900 两栏 995/374，卡片 85/95/198/382 与 `scrollHeight` 全等，侧栏超长 135px 由自身滚动带走；
1512×982 卡片 91/102/213/409 全等，标题与角标不再被削顶。

回归：`selftest_view.py` 20 条仍全绿（三处 1599 断言改回 959，「卡片不压扁」用例保留）。

## 1.30.19 — 2026-11-27（笔记本回到单列；侧栏卡片不再被压扁；航次标签按状态排序）

三条都是宽屏下的实看问题：

1. **笔记本被锁在两栏**：单列门槛原在 `max-width:959px`，1280–1512 的笔记本一直是左右两栏。
   抬到 `max-width:1599px`——笔记本（含 1512×982）走「一屏底片 + 一列流淌」，两栏只留给 ≥1600 的外接屏。
2. **右侧卡片被压扁、字被切**：`#side` 是 flex 列，行高不够时 flex 先缩卡片（`flex-shrink:1`），
   再被 `.card{overflow:hidden;clip-path}` 把字切掉一半。加 `#side>*{flex:0 0 auto}`——
   卡片保持自身高度，放不下就让侧栏自己滚。实测 1920 卡片 70/102/175/392 与 `scrollHeight` 全等，
   侧栏 789 内容 / 773 可视，滚 16px 到底。
3. **航次标签排序**：`tabRank()` 在航（planning/implementing/testing/fixing/reviewing）排 0、
   待命 1、靠泊 2、搁浅 3、已入港/停航 4，再按原序稳定排；跑完的趟不再占住最左那几个位。
   排序只作用在标签条，⛔ 不动 `S.tasks` 本体与选中项。

回归：`selftest_view.py` 19 → 20（新增「单列门槛／卡片不压扁／标签排序」断言）。

## 1.30.18 — 2026-11-27（渐变带压进位图边界，接缝消失）

上一版只把纯色过渡放在位图**外侧**（`smoothstep(0.0,0.035,out_)`），位图边界仍是一条硬边，
一入水就像贴上去的。改成以带符号距离 `sEdge=max(|p.x|,|p.y|)-2.0` 过渡：
`smoothstep(-0.36,0.02,sEdge)`——渐变带向位图内压进约短边 9%（900 高约 80px），边界前后一起化开。
`out_`（只取正值）继续管空白区的纯色沉底与焦散遮挡，两者不互相顶。

回归：`selftest_view.py` 19 条仍全绿（过渡带断言改指新记号）。

## 1.30.17 — 2026-11-27（空白区改纯色渐变；窄屏日志卡收高；320/768/长日志/错误态补验）

> 版本号避让：1.30.16 已被并行线的「船坞容量」占用，本线顺延到 1.30.17。

1. **位图外的补色区改成纯色渐变**（原先是「边色 + 噪声 + 焦散漏色」，宽屏两侧会显出一条花花绿绿的带子）：
   - 边界改按**未被水波推过的** `p` 判定（`float sx=max(abs(p.x)-2.0,0.0)`），
     ⛔ 不再用 `uv` 判——位移会把 `uv` 推出 0..1，位图被抹进空白区，接缝跟着跑到屏幕边上；
   - 空白区 `edgeCol`（该侧边色一维混色）→ `deepCol`（`(四边和)*0.25*0.55`）沉下去；
   - 收尾 `col=mix(col,flatCol,blank)` 把焦散/折光/颗粒一并挡在位图内，噪声项乘 `1-smoothstep(0,0.05,out_)`。
2. **窄屏日志卡收高**：`min-height:44vh` → `clamp(200px,30vh,340px)`，768×1024 竖屏不再空出半屏黑板。
3. **四项补验**（`audit` 未覆盖项收口）：
   - 320×568：`scrollWidth==clientWidth`、标签 44px/12.5px、告警与旁白正常折行；
   - 768×1024：单列、标签 44px、侧栏满宽，日志卡收高后首屏见得到 side 卡；
   - 长日志：`#stream` 的 tail 在 Python 侧已截到 12 行；注入 600 行压测仍 build 18ms、滚动 p50/p95 ≈0ms、
     帧 p50 16.6ms / p95 19.7ms —— 长日志不是这层的瓶颈；
   - 错误态自动恢复：掐掉 8907 后 `#err` 变 `block`「读取 .aurora 失败：TypeError: Failed to fetch」，
     服务复起后 `#err` 自行 `display:none`，卡片与轮询继续，⛔ 不需要刷新页面。

回归：`selftest_view.py` 18 → 19（新增「空白区纯色渐变／窄屏日志卡高度」断言；两条旧断言改用新记号）。

## 1.30.16 — 2026-11-27（船坞容量：一句「全部开航」不再等于「全压下去」）

症状是用户问「全部发船会不会吃力」，而并行器答不出来——它只有 `--jobs`，默认 2、上限 4，
跟本机此刻多忙毫无关系。8 核 16G 的机器 load 124、空闲盘 21G、`allowed_paths` 看着每张 1 MB、
worktree 实际 330 MB／卡，六张齐发是先把自己压沉。

1. **新增 `scripts/aurora_capacity.py`（只读）**：五路读数——核／负载／可用内存（psutil →`vm_stat`
   →`/proc/meminfo` 三路降级）／空闲盘／在航卡——算此刻能开几条航道，每条理由都印出来。
   读不出的进 `unknown` 并按保守档估，⛔ 不当「没限制」。零依赖；装了 psutil 只多一路增强。
2. **盘按整仓检出算**：`checkout_mb()` 量整仓（跳过 `.git`／`.aurora`／`.venv`／`node_modules`），
   因为卡上 `allowed_paths` 的体积冒充不了 worktree 的体积——把最贵的一项算成零，是这次最险的坑。
3. **批次排法**：改执行器本身（点到 `aurora.py`／`aurora_parallel.py`／`aurora_capacity.py`／
   `selftest.py`／`executor.py` 或本 skill 的 `scripts`）独航，且**排在所有独航批最前**——
   它一落地，后面下水的卡读到的是半旧执行器，越早改完越好；重卡（成本 ≥6／超时 ≥2h／坞位 ≥5）独航，
   其余独航批按成本降序；
   同坞聚簇成队、队内串行；每批不超过航道数、不超过空闲盘六成；单队就超的进 `refused` 并说清缺多少盘。
4. **默认行为改成「只发第一批」**：不带 `--tasks` ＝ 全部开航 ⇒ 先印容量与批次，只发第 1 批，
   余下印成「留待下一批」；`--next`／`--batch N` 续发；`--tasks` 点名照发；`--jobs N` 显式指定航道；
   `--force-all` 才一次全发，且自己打一行警告。`--plan-only` 只印不发。
5. **卡集口径改成「索引 ∪ 盘上」**：病灶实证——索引一度只剩 16 张、盘上 19 张，
   `github-l4st-account-refit-p1`、`github-zojuta-lite-refit-p1`、`sync-zojuta-to-lite` 三张在索引里
   凭空消失而定义完完整整；只信索引＝静默少发三趟船。`load_all_cards()` 供预检与并行器共用，
   `intake` 写回时按并集补并印一行。
6. **预检也报容量与批次**：`preflight` 末尾接同一份算法（⛔ 只读：不改批次、不改 state、不发船）。
7. 文档：并行段改写为「默认按本机现状分批」，算法／批次排法／卡集口径下沉 `references/parallel.md`。

体量：SKILL.md 499 行（硬限 500，动前先等量下沉）；新增 1 个脚本＋1 份 references。

## 1.30.15 — 2026-11-27（超宽屏侧栏封顶；四项补验收口）

1. **超宽侧栏封顶**：`#ui` 右侧原 `minmax(230px,34%)`，2560 宽下被拉到 870px、卡内一半留白；
   改 `clamp(300px,26vw,460px)`，实测 2560 下侧栏 460 / 日志 2026，1440 下仍按 26vw = 374px。
2. **四项补验结论**（`audit` 时未覆盖的项，本轮逐项取证，不改动代码的部分只记结论）：
   - 1920×1080 与 2560×1200：`scrollWidth==clientWidth`、标签 32px/12px、`#tabs` 无 `ovf`；
   - 640×400（≈1280@200% 缩放等效）：无横向溢出，17 个越界元素全在 `#tabs` 内被裁，标签 44px/12.5px，单列可读；
   - 动效前段帧序（90/220/420/700/1200ms）：`#live` opacity `0 → 0.881872 → 1 → 1 → 1`，`#still` 全程在位——
     首帧即底片在位、卡片与标签已可读，背景 0.7s 淡入，不抢主体；
   - 触控：CDP `Input.dispatchTouchEvent` 在 375 宽点第三枚标签，选中迁到 `lescio-x1`、`#tname` 变 `lescio 1`、
     焦点落 `role=tab`，无 hover 依赖。

回归：`selftest_view.py` 17 → 18（新增「超宽侧栏封顶」）。

## 1.30.14 — 2026-11-27（浮龟评审整改：触控尺寸、安全区、首帧加载态、边色归一）

`审` 一轮按 `review-rubric.md` 走查，无 P0、四条 P1，全批后逐条落地。只动 `aurora_view.py`。

1. **触控目标**：窄屏 `#tabs [role=tab]` 28px → `min-height:44px`，字 11.61 → 12.5px。
2. **桌面标签字号**：`font-size:.8em` 被 `--fs` 缩到 9.92px，改 `max(12px,.8em)`（实测 12px），`min-height:32px`。
3. **底部安全区**：`#err` 的 `bottom:10px` 改 `calc(10px + env(safe-area-inset-bottom))`，字号 10.8 → 11.5px；
   原先 iPhone 手势条会压住错误条（`grep safe-area-inset` 原本 0 处）。
4. **首帧加载态**：原先首次 `/api/state` 未回时 `#stream` 是空的，弱网下与「仓库真的空」同形。
   现在脚本启动先立「正在读取 .aurora…」（`S.boot=0` 时），首次取数成功才 `S.boot=1` 并清掉占位、再允许显示空仓文案。
   踩坑：只加 `renderState` 里的分支不够——`poll` 首次调用前根本没人渲染，占位必须在首调前种进 DOM；
   种了不清又会留在日志顶上（`appendLog` 只追加），一并补了清场。
5. **边色归一**：`edgeTint()` 原本四边各用各的（左 `#595d5c`、右 `#2e4a5d`，宽屏两侧一深一浅），改左右并成均值、上下并成均值。
6. **补色区缓沉**：`floorCol*=mix(1.0,0.80,smoothstep(0,0.62,出界距离))`，超宽屏两侧不再像一块空底板。
7. **小字抬到 11px 起**：`.tabcap`／`.tabcount`／`.stat .k`／`.more`／`#err`。
8. **评审表第 4 条撤回**：当时按 `backgroundColor` 判「卡片透明」，实际 `.card` 的底色在 `background-image` 的第三层
   `linear-gradient(…rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%)` 里，实拍日志区底色 `#12161b`、正文对比 16.57:1——
   这条判据本来就过，⛔ 不动它。教训：读计算样式要连 `background-image` 一起读。

回归：`selftest_view.py` 16 → 17（新增「触控 44px／12px 地板／安全区／首帧加载态／边色归一」）。

## 1.30.13 — 2026-11-27（底图内化：水面读仓内素材，素材缺了也不许整片背景消失）

症状是用户打开网页说「动效背景直接消失了」。不是窄屏降级，是全平台一起黑。

1. **病根一：底图是云盘外部文件。** `DEFAULT_FLOOR` 指向云盘里那张 `蓝图地形图-handled2.jpg`，
   同步端把它锁成占位／不可读，服务端 `read_bytes()` 抛 `OSError: [Errno 11] Resource deadlock avoided`，
   连接当场被打断（连 `HEAD` 都 501）。同一目录里别的文件读得动，就它读不动——`cp`／`head`／`sips` 三种读法全失败。
2. **病根二：启帧挂在素材加载上。** shader 只在 `img.onload` 里 `resize();start()`，
   素材一缺就一帧不画、`#live` 永不 `on`，`#still` 的 `url()` 也空——整块背景静默消失，只剩 `#stage` 的纯色。
   这条是「显示层不许依赖外部素材」的旧账：素材是装饰，⛔ 不许它当开关。
3. **修法**：
   - 底图内化进技能：`assets/floor.jpg`（原图原样，md5 与源文件一致，323K）；
     `DEFAULT_FLOOR` 改 `SKILL_ROOT/assets/floor.jpg`，`--floor` 仍可覆盖，⛔ 默认再指任何云盘路径。
   - `#still` 兜底色写进同一行（`#0e2f3d url(...) center/cover no-repeat`）：图来不来都不留黑。
   - shader 加 `fallbackFloor()`：`img.onerror` 时现画一张同色调池底（渐变＋细网格＋柔光斑），
     `feedTex()` 统一上屏并 `resize();start()`，动画不因素材缺席停摆。
   - 服务端 `/assets/floor.jpg` 包 `except OSError` → 404，⛔ 让一条读失败打断整条连接。
4. **附带一档**：真图着色后比「底图没加载、只剩焦散」那版重得多（地形浮雕＋彩虹环压住正文），
   给 `#still,#live` 加 `filter:brightness(.60) saturate(.65)`，只动滤镜，⛔ 不动 shader、不改素材像素。
6. **位图不许拉伸**：原来片元里 `texture2D(uFloor,uv)` 让 1:1 的方形位图铺满任意宽高，出界靠
   `CLAMP_TO_EDGE` 把边缘像素拉成丝——宽屏两侧、竖屏上下都是「被抻开」的观感。改成：
   位图落在最短边那一格（uv 0..1 就是原比例），出界方向按**该侧边缘色**补，用 `smoothstep(0,0.18)` 化开接缝。
   边缘色不是手写 hex：`edgeTint()` 把位图缩到 32×32、只取最外两像素，算出上下左右四条边主色，
   同时喂给 shader 的四个 uniform 与 CSS 变量 `--floor-edge`（海报层兜底同色），换素材颜色自动跟着换。
7. **回归**：`selftest_view.py` 13 → 16（新增「底图缺了背景不许消失」「默认底图必须内化在技能内且不是云盘路径」「位图按比例＋边缘色渐变补」）；
   主自检 290/290；SKILL.md 499/500；外发体检 shipped 文件 0 处硬拦。

取证口径记一笔：headless Chrome 的 `--window-size` 有约 500px 下限，窄屏与真视口一律走 CDP
（`--remote-debugging-port` ＋ `Emulation.setDeviceMetricsOverride`），⛔ 拿 `--window-size` 的裁切图当窄屏证据。

## 1.30.12 — 2026-11-27（显示层分层：舞台填满视口、窄屏底片钉住、航次切换升为标签条）

两件都在显示层，只动 `aurora_view.py`，⛔ 不碰真值、判据、CLI。判断是「这不需要卡签字」：
验证手段是四档截图＋两条结构回归，不是人工取舍——所以没塞进 `cards/aurora-refit-p1.md`。

1. **舞台不再钉 1:1**：原来 `#stage{width:min(100vw,100vh);aspect-ratio:1/1}`，宽屏两侧留黑边、
   窄屏把整页缩成一小块，两种都是「机械缩放」。改成填满视口，布局按真实宽高排。
   水面本来就按 uv 铺，不需要正方构图。
2. **窄屏（<960）改成「一屏底片＋一列流淌」**：`#still`／`#live` 改 `position:fixed` 钉在视口，
   内容单列在它上面滚。这一条是真正的病根——原先后台层绝对定位在 `#stage` 里，
   页面一长，`cover` 就把 16:9 的位图拉到几千像素高（糊成一片），水面 canvas 也跟着变巨大。
   现在位图永远按视口裁切，`background-position:50% 34%` 固定焦点；叠一层竖向压暗把可读性拿回来。
3. **动效按视口封顶**：`capTier()` 只看 `innerWidth`（<960 → still，<1280 → half），
   与「机器跑不动自动降档」取更小的一档。⛔ 不写 localStorage——窄屏不是机器不行，是这块屏不需要；
   跨断点由 `syncFx()` 换一次档，⛔ 不在每次 resize 重启循环。
4. **航次切换从卡里搬出来**：原来 `#tasks` 是 `#head` 卡内部的一个 `div`（一行小胶囊），
   视觉上像那张卡的字段，没人知道那是切换航次的入口。现在是整栏通宽的一条 `role=tablist`
   （`role=tab`／`aria-selected`／`aria-controls`／roving tabindex），站位在告警条与正文之间——
   浏览器标签页的位置。`←/→/Home/End` 可切；溢出横向滚 + 当前项手动算 `scrollLeft` 滚进视野
   （⛔ 不调 `scrollIntoView`：那会连带纵滚一下，窄屏上等于页面自己跳）。
   ⛔ 删掉「更多 +N ▾」：把入口藏进二级菜单，正是这条要治的毛病。
5. **两个踩出来的坑**：① `#ui>*` 的 `min-width` 默认 `auto`（=min-content），告警正文是 `nowrap`，
   min-content 能到 900px+，于是整页被一条告警撑宽——钉成 `0` 才压得下去；② 窄屏 `#stage` 写
   `width:auto` 会被解析成收缩盒（实测 939px），必须写 `100%`。
6. **回归**：`selftest_view.py` 11 → 13 条（标签条在卡外＋旧容器消失＋不再有下拉；窄屏那段里
   ⛔ 出现任何 `transform`，背景改 `fixed`，动效封顶函数在）。取证 320／375／768／1024／1440 五档，
   另验键盘切换、`aria-selected` 随切随动、单卡时标签条自动收起。

## 1.30.11 — 2026-11-27（技能连锁：收卡时算出「该读哪几卷」，建议位＋环境变量递过去）

用户要的是「发给天明渡的活，自动挂上它用得着的技能」。评估时先拆了一件事：**「相关」有三种**，
压成扁平清单会让一条卡挂一串无关的卷。这一版按拆开后的形状落地。

1. **`scripts/skillchain.py`**：扫 `<技能库>/*/SKILL.md` 的 front matter 取 `name`／`description`，
   别名从目录名拆（`来雪亭Lesciotia` → 来雪亭／Lesciotia）。跳过符号链接——本库里有指向另一技能的别名链接，跟着扫会把一个技能算成两件、名字还跟目录对不上。
2. **两种关系，⛔ 不混**：`touches`（卡要动的路径落在某技能目录里）只挂**它自己的自检**；
   `applies`（卡里点了名）才挂正文。最多 3 件，`applies` 排前，每条带 `why`。
   ⛔ 不猜「产出物类型该用哪卷」——那要模型判断，误报代价不对称（多带一卷＝几千 token＋带偏实现器）。
3. **建议位 `skills`**：`intake` 写进卡（`[{name, path, relation, why}]`），⛔ 不动
   `acceptance`／`allowed_paths`，⛔ 不进 `ready` 合取；发船时拼成 `$AURORA_SKILLS`
   （一行 `名字｜路径｜关系｜为什么`），读不读、读多少由实现器定。卡上已有 `skills` 时⛔ 不覆盖。
4. **索引来自磁盘，不是常量**：`aurora skills --build` 把本包带出去的技能扫成
   `chain.manifest.json`；`AURORA_CHAIN_MODE=scan|manifest|off`、`AURORA_SKILLS_ROOT` 可覆盖。
   公开版用 `manifest` 只认清单——**后期往 GitHub 加技能＝放目录＋重跑 build**，⛔ 不改匹配器。
5. **`preflight` 印连锁**：卡上有就印；没有就算一份建议（`--skills-mode off` 不算），
   `touches` 顺手列出该技能自带的闸，⛔ 本件不代跑。`intake --no-chain` 一键不挂。
6. 判据表补 `skill-chain`（notice，带真用例作证）；SKILL.md 新增「技能连锁」一节（497／500，
   顺手把「来源游标」那节压成三句腾出位置）；机制与发布流程见 `references/skill-chain.md`。
   自检补 10 条（不跟符号链接／两类各命中一次／上限三件／空白不挂／写建议位不进裁决／`--no-chain`／
   人写的优先／清单模式只认清单／环境变量形状）。自检 290/290。
   未取用任何第三方代码，⛔ 无需外部署名。

## 1.30.10 — 2026-11-27（告警条正文只占一条高：超了折叠，点「展开」看全文）

用户实拍：同坞那条把 5 行正文摊在横幅下，整块告警区被一条长文吃掉。要求很直白：
**警告正文只允许占一条高，超了就折叠。**

1. **正文一条高**：`.notice .ds` 改 `nowrap + ellipsis`；`.notice.open .ds` 才 `white-space:normal`。
   收起时整条告警＝标题＋一行正文，高度恒定，不再随括号里点了几张卡而涨。
2. **只在真溢出时才给「展开」**：渲染后用 `scrollWidth - clientWidth` 量，没溢出就 `hidden`；
   `ResizeObserver` 盯着，窗口变宽后不再溢出就自动收回去。⛔ 不给短句也挂一个按钮。
3. **按钮挪到标题行**：`展开／收起` 跟在标题后面，收起态因此只有两行高（⛔ 不在正文下面再占一行）。
   展开态放全文并自动换行，按钮变「收起」。
4. **顺手修掉一个溢出洞**：`.notice>div{min-width:0}`——正文列是 `1fr`，不给它 `min-width:0`
   的话 `nowrap` 会把整条告警撑出卡片，文字压在 × 按钮外面（第一版实拍就撞到了）。
5. 取证：`/tmp/cl`（12 张卡撞同一文件）起服务实拍收起态；另用真页面 CSS 渲一张
   收起／展开并排图对照（`/tmp/od/notice-collapsed3.png`、`/tmp/od/notice-both.png`）。
   视图自检 11/11；主自检见下条。

## 1.30.9 — 2026-11-27（发船前必须有卡：收件口、卡级船员、批次门、自动串行）

起因是用户那句「任何进天明渡的活，发船前都得有一张合规航卡」。核查后如实回答：没有——
卡只能整批 `init --file` 或 `setup --interview`，校验挂在下游，船员是本机全局一份，
同坞只在并行器里报、单卡 `run` 根本不看别的卡。这一版补四件，并明确否决了第五件。

1. **收件口 `aurora intake`**：一张卡一个文件（Markdown 带 ```json 围栏，或纯 `.json`）。
   收时做两检——`validate_task` 验字段，`preflight_refusals` 验「这卡有没有可能 ready」；
   任一硬拒就不入库（索引与 per-task 目录都不动）。收进来的卡多一段 `origin`
   （`file`／`note`／`sha256`／`ingested_at`），出处那行由 `> 出处：…` 提供，缺省就空着，⛔ 不编。
   id 已在库也拒；例外只有「库里那张仍是 pending ＋显式 `--force`」——跑过、签过字的卡不给替。
   `--dry-run` 只报收不收，一张不写。
2. **卡级船员 `crew` 段**：四席（sailor／captain／mate／second_mate），每席命令串或 `{command, model}`。
   **整席覆盖**，⛔ 不做字段半合并（免得造出「命令取自卡、模型取自全局」的组合）；没写的席仍用全局。
   这就是「为某个航次单独指定船长、大副而不动全局」的那条路。`probe_cached` 见到 `_card_override`
   就⛔ 不写回 `~/.config/aurora/crew.json`——那是另一条船的账。
3. **批次门 `preflight`（`--all` 语义）**：只读，不改 state、不发船。逐卡闸门齐不齐、
   四席缺谁／哪席可执行文件探不通（只查文件在不在，模型落档留到发船深探）、
   `cost_ceiling` 之和、同坞处数与自动串行组、并卡候选。退出码 `4`＝有硬伤。
   撞坞扫不出来时印「这轮没扫」，⛔ 不写成「没冲突」。
4. **并行器自动串行**：撞同一处的卡默认排一队——分派前在本进程的 task 副本上给同一簇的卡
   赋同一个 `berth-xxxxxxxx`，靠组锁排队；卡文件与索引一个字不改。`--no-auto-serial` 关掉。
5. **⛔ 没做的（用户否决）**：自动并卡＋先发后告知。并卡要改任务边界（判断不是读数）、
   会把证据／指纹／回滚粒度搅在一起、签字对象变糊；串行拿得到同样的防撞效果，且不碰卡内容。
6. 判据表补 `intake-gate`（gate，带真用例）、`card-crew`、`auto-serial`（notice）；
   SKILL.md 新增「收卡与批次门」一节（同时把「有限二叉树」压成指针，行数守回 497／500）；
   机制与坑另立 `references/intake.md`。自检补 10 条（收卡两向、dry-run 不写、id 三态、
   卡级形状与不写回、批次门读数、只读不推状态、自动串行与开关）。
   **并发用例显式加 `--no-auto-serial`**：它量的是线程池真并发，不是撞坞策略。
   自检 280/280。未取用任何第三方代码，⛔ 无需外部署名。

## 1.30.8 — 2026-11-27（撞坞按「处」聚簇：66 行压成 1 行，外加可粘贴的串行组）

起因是真实读数：13 张卡里 12 张都声明同一个 `check-shape-parity.py`，两两清单于是印了
66 组（= C(12,2)）——同一个问题报 66 次，人只会学会跳过这一栏。

1. **`berth_clusters()`**：用连通分量把 `berth_overlaps` 的对并成簇（嵌套坞位因此自然归一处）。
   一簇只报三样：那**一处**的名字（覆盖数相同取更具体的路径，故 12 张卡时印的是那个文件、
   不是它所在的目录）、簇里的卡、对数。`unknown` 仍单列，⛔ 不进「无冲突」。
2. **可粘贴的串行组**：每簇给一段 `"resource_group": "berth-xxxxxxxx"`（8 位 hex，由那处的名字定）。
   同簇各卡写同一段字符串 ⇒ 运行时真串行，而证据、指纹、回滚粒度仍各归各卡。
   ⛔ 本件不代改卡、不改批次、不进裁决。
3. **「疑似同一件事」候选**：同簇内 `acceptance` 指纹相同、且真撞同一处的几张卡单列一行。
   这是「并卡」唯一安全的形态——只点名，合并仍由人做（并卡会把证据与签字范围搅在一起）。
4. **视图跟着换形状**：告警条从「N 组撞坞」改成「N 处撞坞（M 张卡，K 对；扫了 S 张）」，
   每处写清要串行的 `resource_group` 与并卡候选，仍只提醒。
5. **旧清单退到 `--verbose`**：聚簇是默认形状，逐对明细要捞还能捞。
6. 判据表补 `berth-cluster`（notice，带真用例作证）；自检补 5 条（12 卡聚 1 处／组名形状／
   指纹相同才凑并卡候选／不撞就没有簇但 scanned 仍记／`--verbose` 两种形状都在）。

## 1.30.7 — 2026-11-27（产品债四笔：取票、提交、端口、停因）

四笔都是实测撞出来的，不是推演：

1. **评审取票改两把尺 + 重问**（`review_bridge.py`）
   - `parse_verdict()` 先扫全文所有 `{…}` 片段（`raw_decode` 逐个试），再回落末行；容忍 ``` 包裹与夹散文。
   - 取不到票时**重问一次**，且 `repair_prompt()` 把上一轮原话的**尾巴 1500 字**带回去——
     ⛔ 只发「只回一行 JSON」等于让模型空口猜一张票，比 abstain 更坏。
   - abstain 理由拆成三种：`输出被截断（finish_reason=length）`／`两轮都没有可解析的票`／`通道断`。
     ⛔ 不再一律写「模型未给出合规末行」——那句话把额度、态度、网络混成一件，
     实测 `lescio-pyramid-p2/logs/0003-review.log` 原文停在「3. ✓ CSS」，桥却报「末行不合规」。
   - HTTP 通道 `max_tokens` 6000→9000（额度一半花在 reasoning_content），并回传 `finish_reason`。

2. **提交通路真能提交**（`aurora.py`）
   - `commit_task` 里 `for path_root in ...` 却用 `root` 的 `NameError` 修掉；`is_within` 收到字符串时被按字符迭代，改为先 `Path()`。
   - 提交正文走 `-F` 临时文件：反引号、换行、`$HOME` 原样保留（`-m` 会被 shell 再吃一遍）。
   - 新增 `-m/--message`；提交后把 sha 写回卡并同步 `.aurora/tasks.json` 索引；`state=committed`。
   - `--ref` 自动回落：工作区干净（改动已提交）时按 `HEAD^..HEAD` 取 diff。⛔ 否则评审席收到空 diff——matrix 卡整轮作废就是这条。

3. **GUI 端口段挪出争用区**：`PORT_RANGE` 8765–8784 → **8870–8889**。
   实测 8765 起那一段同时被别的 skill 的自检预览页与中断的 run 占着（8766–8769 四只残留），
   真 GUI 与残留夹在一起时来雪亭 `selftest` 整轮 FAIL；同一份代码清完端口再跑 2/2 绿。
   `reap_stale_views()` 仍是「只回收仓已不在磁盘或位于临时目录的」，⛔ 不碰别人正在看的真仓。

4. **停因不再把环境债记成代码红**：失败信息为空时不再写成一句「不过」，
   由第 1 条的三种 abstain／失败理由与 `output` 尾段兜住（同一处改动）。

五闸：`selftest.py`、`selftest_view.py`（11 例）、`selftest_bridge` 全绿。

## 1.30.6 — 2026-11-27（判据当数据管：已知红登记／缺口栏／索引单向生成／闸门要武装过）

形状借自 DeskFleet 的四样「判据管理」做法（`checks/baseline.txt` 的登记制、
`create-pr-with-evidence` 的「证据／缺口」那一栏、`checks/gen_index.py` 的索引单向生成、
「guard 未 armed 不许声称 blocked」），**判据全部自拟**：⛔ 未取用其代码与规则文本，
⛔ 不引入 265 条规则那样的规模，也 ⛔ 抄它的 MIT 署名——本库没有一处第三方代码。

1. **已知红登记（`scripts/selftest-baseline.txt`）**：一行「用例名 :: 为什么算已知 :: 复查日期」。
   登记过的红只印 `KNOWN`、不拦回归；**没登记的红立刻变召回**（`UNFIXED`，rc=1）。
   坏行直接 `ValueError` 停下，⛔ 不静默跳过。每次复跑都把登记行连同原因与复查日印在屏幕上
   ——豁免不等于闭嘴，看不见的豁免会变成永久豁免。`--no-baseline` 可绕开基线只看裸读数。
   首条登记：`same task cannot run twice in parallel`（靠 0.5s 抢锁，负载高必假红；
   已 A/B 证过非本轮引入、锁本身正常；复查日 2026-12-31）。
2. **缺口栏（`gaps`）**：卡上可写 `known_gaps`（只收非空字符串数组，⛔ 不参与判）；
   引擎另按现有判据认定三条里的前两条——「有 goal 无 goal_check」「`approval_policy=none` 故独立票豁免」。
   两者合进 `receipt.gaps`，`result.md` 单开「## 没验的（gaps）」逐条点名并注明**这栏不参与放行**；
   没有缺口时写「无（三类证据到齐，且卡上没声明额外缺口）」并补一句「『无』是按现有判据算出来的，
   ⛔ 不等于这段代码全对」——「无」是个结论，得交代它的来源（§2.386 零条目不算通过）。
   靠岸说明加一行「没验 N 条」，⛔ 不把缺口混进 `ready` 合取。
   成本那条**没进缺口栏**：多数卡不上报用量，每张卡都报一次会把这一栏吵成没人读的噪音；
   成本读数的边界仍由 `meter` 与规则 16 承担。
3. **判据索引单向生成（`judgments/` ＋ `scripts/gen_index.py`）**：一条判据一个文件，
   头三行固定（`# id`／`> 一句话`／`> kind:`），可再给 `> proof:`；`references/judgments.md`
   由生成器从 `judgments/` 生成，⛔ 手改即红（`--check` 比对全文，自检里跑）。
   首铺 17 条：8 条闸门（gate）／6 条提醒（notice）／3 条规矩（rule），每条都点名一句真能验它的自检用例。
4. **没武装过的闸不许说是闸**：`kind: gate` 必须给 `proof:`，且那个用例名要真出现在
   `scripts/selftest.py` 里，否则生成器直接拒收（不是警告）。只有「真拒过一次」的判据能叫闸，
   其余一律降级为提醒——提醒只出声、不动裁决。这条把 `panel`（能拦不能放）、同坞预警、
   探活 `landing_unverifiable` 之类的边界从「口头说明」变成机器可查的分类。
5. **停卡补 `result.md`（本轮自检抓到的真漏）**：`attempts_exhausted` 这条路以前只写
   `receipt.json`，而 `status`／停因表一律把人指向 `evidence/result.md`——指过去是空的。
   现在停卡同样落一份航次报告（停因／停点／各闸结果／改动清单），并由同一份 `gaps_section`
   补上缺口栏；`receipt.gaps` 在停卡回执里也有了。⛔ 找这一条纯属意外：新用例写的实现命令
   少建一层目录，卡停在 stuck，才发现停卡没有报告。
6. 自检补 7 条（基线往返／基线坏行报错／缺口栏两向／停卡也有 result.md／索引漂移即红／
   闸门缺 proof 与假 proof 被拒收）。体量：主文件仍 496 行；新增正文都落在 `judgments/` 与
   `references/judgments.md`。

## 1.30.5 — 2026-11-27（视图三件读数件：航迹点／探活句／告警条）

形状借自 DeskFleet 的三处读数习惯（`ScheduleRunDot`／`ChangesPanel.unavailable`／`AgentLiveNotices`／
`TeamMachines.status`），**只借形状，判据全部自拟**：⛔ 未取用其代码、配色与组件，也没有引入任何前端依赖
（⛔ 它的拖拽多窗口、按会话存布局、pin 一律不借——`SKILL.md` 的「零安装、可无头」是硬边界）。

1. **一趟一个点（航迹）**：`attempt_dots(attempts, max)` 把每轮压成一个点，红／绿／虚线三色，
   tooltip 写清「哪一段触浅」（实现器／构建／试航／会审／目标）。数据本来就在 `/api/state` 的
   `attempts` 里，⛔ 不新增后端字段、不复算裁决。
   **0 趟也占位**：空白会被读成「一次过」（配套判据库 §2.386）；没落 `ok` 读数的轮次涂虚线，⛔ 不替它判成红或绿。
2. **探活句（三态说人话）**：`probe_state`／`probe_line` 把「没探过」与「探过没过」分开——
   ⛔ `ok is None` 不再灰点糊过去（§2.341 缺席式断言在空域恒真）。探活结论是整批一笔记的
   （`crew.json` 的 `probe_cache.at`），所以每席共用同一时刻，⛔ 不按席编造「刚探过」；
   过 `PROBE_STALE_S`（900s，与 `crew.probe_cached` 同值）才附「已过期，发船前会重探」。
   时间戳落在未来（时钟差）不报「刚刚 · 已过期」这种自相矛盾的句子。
3. **告警条**：`collect_notices` 让撞坞／成本闸／船员探活三件事在横幅下并排站着，各按各的判据出声。
   撞坞复用并行器的 `berth_overlaps`（⛔ 不在这里另写一份），并单独报 unknown；**扫不了要出声**：
   并行器读不进、任务卡读不出，都出一条 info「这轮没扫」，⛔ 不静默当「没冲突」。
   id 由「种类＋正文」定，正文一变就是新的一条；前端关掉后按 1800s 重说一遍，⛔ 不做「关了就永远闭嘴」。
4. **只读红线没动**：三件全是读数，任何一条都不改批次、不改 `state`、不写 `.aurora/`、
   不 commit／push；⛔ 视图里没有一处能替人做决定。
5. 自检补 9 条（零趟不算过／按趟上色且说得出哪一段／无 ok 读数涂虚线／未探过不写未通过／
   TTL 前后两种说法／未来时间戳不自相矛盾／撞坞与超支各出一条且没超支不出声／无成本条／id 稳定）。

## 1.30.4 — 2026-11-27（同坞预警：发船前先报哪两张卡要动同一处）

1. **`aurora_parallel.py` 分派前加一道静判**：两张卡都声明要动同一处（`allowed_paths` 相同、
   或一方裹在另一方里——`src/` 与 `src/search/` 算撞），先印一行 `[同坞]`。船坞只有一处，
   两条船同时靠就必有一半的活白做。
2. **三态分开记，⛔ 不把「没扫到」当「没冲突」**（配套判据库 §2.386 零条目不算通过）：输出固定报
   「扫了 N 张卡：M 组撞坞」，N=0 与 M=0 不是一回事；`allowed_paths` 读不出的卡单列 unknown，
   ⛔ 不进「无冲突」那一栏（配套判据库 §2.341 缺席式断言在空域上恒真）。
3. **判据自拟，只用卡上已有的字段**：不从标题／描述里抽词猜路径——那类分词判冲突误报不可控，
   卡上没那句话时还会静默返回空。未取用任何第三方代码，⛔ 无需外部署名。
4. **只预警，不动裁决**：不改批次、不改 `stage`、不改 `state`、不进 `ready` 合取；要真串行仍靠
   卡上显式 `resource_group`（那是运行时锁），这条只让人先看见。
5. 自检补 5 条（同坞命中／嵌套算撞／各在各处时 scanned 仍记 2／unknown 不当无冲突／预警真的印进分派输出），
   两向都验：先证它抓得住真撞，再证不撞时不乱报。
6. 顺手把主文件从硬限外拉回来：`SKILL.md` 原 520 行已超 500 行硬限，本次把「外部网关接口」「计量（opt-in）」
   两节整段下沉到 `references/gateway.md`（含第三节公共判据「把那个数字删掉，裁决会变吗？」），
   原位留四行摘要＋一句指路；并行节补一条同坞预警。`SKILL.md` 520 → 492 行，⛔ 没删任何现有判据。

## 1.30.3 — 2026-11-27（船名概率分配：ID 33.33%／东十四 9.33%／其余均分）

- 船名不再「有身份源就 100% 用身份名」，改为按 hostname 确定性掷骰分配：
  **用户 ID 名 33.33%**（`git config user.name` > `USER`）、**东十四号 9.33%**（彩蛋份额的 14%）、
  **其余 36 条真实老船名均分 57.34%**（各约 1.59%）。显式 `AURORA_VESSEL` 仍是硬覆盖，不走概率。
- ⛔ 掷骰用 hostname 哈希，同一台机器反复 status 同一条船；只在落在身份份额时才跑 git（省子进程）。
- 修了一个实现坑：彩蛋分支的 p 需先从 `[1/3,1)` 归一化到 `[0,1)` 再按 14/86 分，否则东十四永远中不了。
- 2 万次虚拟 hostname 实测：身份 33.53%／东十四 8.98%／其余 57.48%，38 种船名齐全；`naming.md` 同步。

## 1.30.2 — 2026-11-27（航海日志默认对局域网开放）

1. **默认绑 0.0.0.0**：`aurora_view.py` 的 `--host` 默认由 `127.0.0.1` 改成 `0.0.0.0`，同网段的手机、
   同事机器能直接打开航海日志；`AURORA_VIEW_HOST=127.0.0.1` 或 `--host 127.0.0.1` 退回只本机可见。
2. **每次发船都印可点地址**：`run`／`aurora_parallel.py` 起页后打一行「航海日志 GUI（只读）→ http://<局域网IP>:8765/?task=<id>」，
   地址独占一行（塞两只地址同一行，宿主界面只认第一只，同事那只就点不开），本机地址另起一行。
3. **取地址不自欺**：用 UDP `connect` 让内核选出口网卡拿 IPv4，⛔ 不用 `gethostbyname(gethostname())`
   ——macOS 上常回 127.0.0.1 或 `*.local` 画名，别人连不上。拿不到就明说「只在本机可见」，不假装。
4. **写清代价**：页面仍无鉴权，同网段谁都能看任务卡与账本；SKILL 里写明「不可信网络先 `--host 127.0.0.1`」。
5. 自检：`selftest_view.py` 补两条（绑 0.0.0.0 时算局域网地址、不传 `--host` 时默认 0.0.0.0），11 条全过。

## 1.30.1 — 2026-11-27（晚清温州出发：江心双塔千年航标彩蛋）

- 新增 `PAGODA_LINES`／`PAGODA_LINES_EN` 层：仅晚清段、温州出港阶段（pending／planning）触发，
  确定性掷骰约 45%。四句均含史实（宋至光绪塔顶燃灯、瓯江千年航标、兼祈福、两塔重合＝进正确航道），
  口吻仍是维护员「老辈人说／据说点了上千年」，⛔ 不写成考据文章。
- 放在 `atmosphere_line` 通用 state 门槛之前判定，让温州出发时也有旁白；非晚清／已出港不触发。
- 中英提示词素材同步补双塔史实；从朔门古港池移走原那句双塔（避免与专属层重复）。
  `voice.md`／`彩蛋提示词.md` 同步。

## 1.30.0 — 2026-11-27（时代带扩到晚清 1877–1999；船名彩蛋备选）

1. **时代带 1912–1999 → 1877–1999**：新增晚清段 `qing_late`（1877–1911），船型为木壳／铁壳帆汽船、
   水砣测深、磁罗经＋灯浮叠标、旗语号灯；天光分支同步（夜航认号灯＋水砣探深，昼航看叠标＋手抛水砣）。
   `ERA_ORDER` 五段，卡上可写 `era: qing_late` 指定。⛔ 同一次任务内仍不自洽不得换船。
2. **默认船名彩蛋**：身份源（AURORA_VESSEL／git user.name／USER）全不可用时，不再硬编码「民主」，
   改从 37 条真实老船名（东十四／工农兵19／康克斯特／海平……）里按 hostname 确定性抽一条——
   对外像随机分到一艘，对内同一台机器反复 status 稳定，不会昨天东十四今天海平。
3. **维护员认知按时代锁死**：ERA_BANDS 每段加 `knows`／`unknows`（＋英文版）词表，中英提示词注入
   「你的认知只到这个年代」——晚清记录员认得水砣罗经、听都没听过雷达 GPS；遇见后世船只只写形状、
   ⛔ 不叫出后世设备名。风物彩蛋（跨时代的船）仍可写，但用记录员那个年代的眼睛看。
   `voice.md`／`彩蛋提示词.md`／`SKILL.md` 的时代描述同步；selftest 时代段断言 4→5。

## 1.29.5 — 2026-11-27（GUI：残留自收、端口池加宽、动效三档降级）

1. **残留查看器自收**：实测本机有 9 只 `aurora_view.py` 挂在 `/tmp/aurora-selftest-*/` 上，把 `8765–8774` 占满——
   下一次 run 的 `ensure_view` 找不到空口就抛错，GUI 静默消失（只在 stderr 留一行「不影响本次 run」）。
   现加 `reap_stale_views()`：只收「仓已不在磁盘」或「仓在系统临时目录」的，**别人正在看的真仓一律不碰**；
   `ensure_view` 找口前先收一遍，并给 `ps` 单独打命令解析仓路径。
2. **端口池 10 → 20**（`8765–8784`）。占满时的报错也带上可操作信息（「均被占用，且无可回收的残留」）。
3. **动效三档，按设备自己往下走**：`60fps → 30fps → 关`。判据只用**相邻两帧的真实间隔**
   （full 期 >20ms 判跑不住 60；half 期 >45ms 判连 30 都难），连推 45 帧才降一档；
   ⛔ 不拿 `draw()` 自身耗时判——GPU 异步，量到的只是提交时间。
   降过档记进 `localStorage`，下次接着用；状态条新增「动效 N fps」一档，一眼看得出当前代价。
4. **手动与系统开关**：`?fx=60|30|off` 锁档（`?fx=60` 可把已降档的机器强行拉回）；`?reduce=1` 与系统
   「减少动态效果」直接到「关」；标签页隐藏仍照旧停帧；「关」档不再响应鼠标涟漪（静态一帧）。

验证：`selftest_view.py` 9 例全绿（新增 3 例：20 口、只收残留不收真仓、占满时报错带提示）；
jsdom 模拟六种设备——16.7ms 停 60fps、30ms 降 30fps、50ms 降到关并停止排帧、`fx=off`／`reduce=1` 直接关、
`fx=60` 在慢机上不被降级；30fps 档实绘 122 次／200 帧（前 45 帧满速 + 其余隔帧）。

## 1.29.4 — 2026-11-26（abstain 不算通过票；改标准自动重开预算）

**1.29.4 补记（评审桥）**：`acceptance_of` 原先只在「传进来的仓库」里找 `.aurora/tasks.json`；
卡在 worktree 里评审时那里是空的，评审席四轮都收到「验收条款整节为空」→ 全 abstain。
现用 `git rev-parse --git-common-dir` 反查主工作树再读卡集（⛔ 不猜层级）。


两件「读数骗人」的事，都出自 `lescio-band-p1` 这张卡：

1. **`legacy_all` 只认退出码** ⇒ 评审席明明写了 `{"verdict":"abstain","reason":"diff 截断"}`，
   结算还是 `review=pass`。于是出现过「两席全 abstain，卡却记 pass、判 attempts_exhausted」的假通过。
   现在按票面判：`fail` ⇒ 不通过；`abstain` ⇒ **不是通过票**（停因 `reviews_vote`，等换席或补证据，别去改代码）；
   `pass` / 取不到票面 ⇒ 记通过（保留旧行为，`print('review pass')` 的脚本照样能用）。
   回执新增 `review_votes`，`pass` 是有票的 `pass`。
2. **「改标准会重来」是句空话**：`acceptance_fingerprint` 只含验收/goal，人把 `allowed_paths` 补上再 resume，
   指纹没变 ⇒ 预算不换段、仍判「已达上限」。现在加 `standard_fingerprint`（验收＋路径边界＋命令＋席次＋实现席＋max_attempts），
   逐段记在账本 `episodes[].standard_fp`。标准变了就**新起一段预算**（`reason=standard_changed`），
   ⛔ 但**不丢 worktree**：放宽路径不是「旧代码作废」。验收真变了才走原来的 `acceptance_changed`（会重来）。

**踩到的坑（写进代码注释了）**：「预算用尽」那条回执会被下一次 resume 重写成**当前**标准，
拿它当「上一份标准」会把证据自己抹掉——所以对比正本是账本里的 `episodes[].standard_fp`，不是回执。

**自检**：`selftest` 243/243（新增两条：全 abstain 必须停在 `reviews_vote`＋票面留痕；标准变更必须重开预算且不出现「已达上限」）。
## 1.29.3 — 2026-11-26（评审桥：让评审席真看见改动）

**事故**：`lescio-band-p1` 一张卡连触两次「两席 abstain」——快照型 说「第三次同一处截断，四个代码文件原文全缺」，
GUI 通道 回 504/429。人是照着提示改了实现、跑了闸门，票却白花：**不是活没干，是证据没递到**。
逐条查下去是四件事：

1. **整段切**（1.29.1 遗留）：快照型 走 CLI 传参，超过上限只能截；早先拼好一整段再 `[:14000]`，
   diff 排在证据之后，次次切在同一个字 ⇒ 三连「原文全缺」。改**分段配额**：头部/验收/改动清单/证据/diff/文件正文
   各有一份预算，谁超谁自己截并留标记。
2. **平分又白给**：13 个文件平分 5.5K，每个 200 字符，评审席看到 13 个「本文件截断」。改**验收条点名的文件优先**，
   点名的 6 个给足，其余只列首行。
3. **证据瘦身**：账本同一行常打两遍，全塞进去等于把预算烧在重复行上；改为只留能判条款的行
   （读数/闸门结论/降级/JSON），且 `evidence/` 下**所有**小文本文件都带上——宿主手跑的 live 产物
   （如 `c-degrade.txt`）早先因「只认四个固定文件名」被漏，评审席自然判「无 live 证据」。
4. **通道情绪**：快照型 的 `ok=false + error=…busy…` 和 GUI 通道 的 429/5xx 早先一律记 abstain，
   看着像评审席不表态。改为**退避重试**（快照型 45/90s、HTTP 30/60s），仍失败才 abstain 并写明状态码；
   `--ref <sha>` 新增，供已 commit 的卡评「该提交相对父提交」——早先 commit 后工作区是干净的，
   一张票连 diff 都没有。

**教训**：评审 abstain 先查桥（卡在哪、切在哪、缺哪段），别先怀疑实现。
## 1.29.2 — 2026-11-26（rework 不许静默吃掉未提交改动）

**事故**：`lescio-corpus-p0` 第一轮 test 挂在「路径写错」这种小事上，按提示 `run --rework` 重来——
`git worktree remove --force` 把整棵 worktree 删了，而 `implementer: host` 下宿主刚写的四个新文件
（抽取脚本、语料 JSON/MD、覆盖闸）**还没 commit**，一起没了。代价：全部重写一遍。

**改法**：删 worktree 之前先看 `git status --porcelain`；有未提交改动就整棵拷到
`<task>/evidence/rework-backup-<时间戳>/`（跳过 `.git`），并在日志里点名「⛔ 将删除 N 处未提交改动，已备份到 …」。
备份失败也不拦人（rework 是人明确要的），但日志记 `!` 一行，让人知道东西会丢。

**教训（对卡）**：`test_command` 在**仓库根**跑，不是 skill 目录——写闸门串必须自带
`cd skills/<skill> && …`，否则第一步就 `can't open file`，白烧一次 attempt。

## 1.29.1 — 2026-11-26（评审桥：找得到卡、看得见改动、读得懂回包）

**起因**：`lescio-cfallback-p0` 首轮两席都 abstain，理由三条都不是「活没干」，是桥没喂到：
验收条款段为空、四个脚本「零 diff」、快照型 回包被当成「没有合规末行」。逐条查证后修五处。

- `task_dir()`：评审命令的 cwd 是**卡的 worktree**，`.aurora/tasks/` 却在主仓 ⇒ 原先只认 `AURORA_REPO`，
  找不到卡就没有验收条款、没有 evidence。改为从 work/repo 各上溯 5 层找 `.aurora/tasks/<id>`。
- `acceptance_of()`：主仓 `.aurora/tasks.json` 读不到时回落读 `<task>/task.json` 里的 `acceptance`。
- diff 改**逐文件**：原先 `git diff HEAD` 一刀切截 24000 字，排在后面的脚本整段被切掉，
  评审因此判「零 diff」。现在每文件各给一份预算，未跟踪的新文件点名并附正文（`git diff HEAD` 看不见新文件）。
- 快照型 回包键：正文在 `assistantText`，不是 `text/content/output`。取不到就回落成整个信封 ⇒
  末行永远不是 JSON ⇒ 无条件 abstain。
- 快照型 提示词截断后再**接回末行要求**（原先 `prompt[:14000]` 把末尾「末行只输出 JSON」砍掉，
  模型给了大段分析也白判）。排障加 `AUR_BRIDGE_DUMP=<路径>`（只在显式给 env 时落模型原话）。

**验证**：同卡用修好的桥复跑 快照型：由「模型未给出合规末行」变为给出实质意见——
「L8 判据已见 diff 且三型红成立，但 selftest 负例零 diff、四脚本仍无 live 实跑」→ 仍 abstain。
⛔ 这条 abstain 是**真意见**，不是通道故障：卡上 test 只登记了 `selftest.py` 一条命令，
其余闸是我在宿主侧实跑、写进交接单的「自述」。下一张卡要把多闸串进 `test_command`，账本才有 live 行。

## 1.29.0 — 2026-11-26（宿主实现模式 + 评审桥加固 + 超时漏杀修正）

**用户令**：「全批。并针对本次天明渡的运行情况，对天明渡做出优化。」

**起因（真事故，两次零落盘）**：`lescio-metrics-p0` 派给水手席（GUI 通道 `GUI 通道一号/spark-x2.6` 脑 ＋ `通用 CLI 宿主` 手）。
① 无 TTY、无 `--auto`：11 分钟 `no_assistant_text`，worktree 零改动；② 伪 TTY ＋ `--auto`（32 号档配方，先在
`/tmp/oc-test` 冒烟确认能写盘）：跑满 `timeout_seconds=1800` 被 `exit -9`，worktree **仍零改动**。原因是每回合
约 2 分钟，30 分钟走不到「写文件」那一步 ⇒ 它只能当脑，不能当手。

- 新增实现席第二态 `implementer: "host"`（`aurora.py`）：预检不再要求 `implement_command`（`adapter_missing`
  只对非 host 卡生效）；实现阶段 ⛔ 不跑命令、不写假 `step`，等 `evidence/implement.done.json`
  （`files_changed`／`gates`／`why_host`）到场后 `run --resume` 续 build/test/评审；没有交接单就停在 `implementing`、
  退出码 3、`result.md` 写明缺什么。新停因 `host_implement_required`／`host_handoff_invalid`。
- 新警告 `slow_brain_timeout`：实现器是外部模型且 `timeout_seconds < 3600` 时提示「慢脑配短超时＝钱白花」——
  把这次事故固化成卡面提醒（⛔ 不拦，慢脑也可能只是在等网络）。
- `review_bridge.py` 加固：`--evidence auto` 自动拼 `.aurora/tasks/<id>/evidence/` 四件（`result.md`／
  `ledger.jsonl`／`implement.done.json`／`verdicts.json`）。`快照型` provider 自动加「禁工具跑命令」前缀并把
  `stdin` 置 `DEVNULL`（不置就挂死在「等待标准输入」），提示词截 14000 字（超了它在非交互下直接超时）。
- `crew.py` 修一处误杀：`probe_review_capability` 曾把 `review_bridge.py --provider 快照型 …` 里的 `快照型`
  当执行器，判「没写 `--mode`」拒卡。现在先认桥（桥自己读 diff／证据，能力在桥这侧），快照型 裸跑仍要 `--mode agents`。
- `run_command` 修一处真漏杀（**这条正是自 1.28.0 起一直挂着的 `timeout terminates descendants`**）：旧逻辑只在
  「父进程还活着」时才补 `SIGKILL`；实测 macOS ＋ Python 3.14 下父被 `SIGTERM` 收掉后**孙进程仍留在同组继续跑**
  （孙 1.5s 就落盘，5s 宽限足够它写完）。改为：`TERM` → 宽限 0.6s → **无条件对整组补 `SIGKILL`** → 收尾 2s。
- 船员正本 `.aurora/crew.json`：水手席定位改 `writer_only`（长文／改写／批量文本），新增 `implementers`
  段写明 host 契约与慢脑教训；备份 `.bak-20261126-pre-hostmode`。
- 自检 ＋5（host 卡过预检／无交接单停 exit 3／桥不被误判／裸 快照型 仍拒／超时漏杀）⇒ **241/241 全绿**
  （长期挂项已修，非豁免）。卡集新增 `lescio-cfallback-p0`（P0-2，host 实现）。

## 1.28.0 — 2026-11-26（豆包模式：一席一会话，档位可核）

**用户令**：「可以把这种使用豆包相关模型的经验，内化成天明渡的豆包模式。」「全批。」

**起因**：本轮换船员时把「CLI 只有一个全局档」误当成「豆包只有一档」。用户指正：豆包 App 的
GUI 能并行开会话、各选各档。于是限制从「豆包的能力」退回「CLI 的参数边界」，设计要改。

- 新增 harness `doubao_gui`（`crew.py`）：命令带 `AUR_GUI=1 AUR_SEAT=… AUR_TIER=…` 即认；
  命令本体仍是 `cli-anything-doubao ask` ⇒ 浅探活查 exe、界面卡死时还能降级 CLI。
- 落档改由「会话头部模型标签」核：读回文件末行 `__AUR_LANDING__{"provider":"doubao","model":"<标签>"}`
  ⇒ `_landing_from_output("doubao_gui", …)` 真读到模型名，⛔ 不拿下发的 `tier` 顶替。
- 探活新增第四态 `needs_gui_probe`：子进程核不到档位时**不假 ok、不判死**，交由宿主读界面补核；
  `needs_reassign` 把它归入警告（与 `landing_unverifiable` 同档处置）。
- 文档：新增 `references/doubao-mode.md`（两通道对比、GUI 派活七步、三态表、串台／焦点抢占／档位被改／
  CDP 未开四种失败处置、降级链、当日实测证据），`SKILL.md` 船员段加指向。
- 自检 ＋4 条（GUI 与 CLI 分流／标签落档／拒造假并交宿主／待核放行不拦），**236/237**
  （唯一挂项仍是既有 `timeout terminates descendants`，macOS 无 `timeout` 命令，与本批无关）。

## 1.27.2 — 2026-11-26（参数来源标明＋公式归塔，清掉第二真值源）

**起因**：反哺判到一半，`配套判据库 §2.197` ④ 反过来纠了我一处——「手上没有返工率数据就明说缺这一项」。
`advise` 里 `p` 的来源写了（「历史样本不足，按 0.5 先假定」），但返工倍数 2.0 只以数字活在算式里，
读者会把假定当实测。

- `forks advise` 现输出 `返工倍数 N 来源：…`，三态：`未实测，按 2.0 假定`／`命令行给定`／
  `命令行给定（闸能抓住，压到 1）`；`--rework` 缺省改为 `None`（由函数判「假定」，不再由 argparse 冒充真值）。
  自检 ＋3 条（假定被标／命令行被标／闸压到 1 被标），**232/233**。
- **公式与临界值搬回正本**：算形态成 `配套判据库 §2.197` 判据⑤，本件 `forks.md` 与 `SKILL.md` 只引编号，
  ⛔ 不再复写（同一编号两个正本＝迟早漂）。同轮反哺落 `配套判据库 §2.394`（前提不成立时结论必须被覆盖）。

## 1.27.1 — 2026-11-26（会算账的种树：费效比＋预判＋隔期对账）

**用户令**：「参照 配套判据库／教院塔 找一个费效比甜蜜点。（比如试着判断用户倾向于做哪个选择之类？）」

**新增 `forks advise`（值不值得分）**——判据照两张真卷，不复写判据句：

- `配套判据库 §2.141`（探测按信息增益÷代价排序，拿到证据就停）→ 分叉是探另一条路，不是「能跑就都跑」；
- `配套判据库 §2.197`（比价比做完一件事的总开销、含返工，⛔ 不比单价）→ 算式：单臂 `1+p×返工`，分叉 `2+簿记`；
  临界 `p*=(1+簿记)/返工`。三档实测：闸能抓住的错 p*=1.15（几乎永不分）、静默错返工 2 倍 p*=0.57、
  静默错且口径进成品（返工 3）p*=0.38（该分）。
- **预算不够两臂时算式作废**，只报「不分」，⛔ 不许与「⇒ 分」同屏并存（旧版真出现过，已修）。

**新增 `forks predict`（猜用户会往哪边改）**——只当过闸臂之间的 tie-break：

- `split --ta/--tb` 给两臂打标签（如 `贴口径,保守`／`最小改动`）；每条用户改判落 `.aurora/forks.json`，
  记默认臂、所选项、两侧标签与当时预判。
- 先验＝标签历史计数＋拉普拉斯平滑，**分母取该标签在两臂上出现过的次数**。
  旧版只数默认臂，`贴口径` 命中率被算成 2.5（>1）——真 bug，已修；实测修正后 0.83／0.83／0.17。
- 红臂永不被预判；无历史时直接拒绝（「没有历史标签，⛔ 不硬猜」），退出码 1。

**新增 `forks audit`（隔期对账）**——教院塔口径：预测＝预登记，先落纸再兑现，事后⛔ 不许改口。
统计改判率与预判命中率，**样本 <3 次不报率**。

自检 221/222 → **229/230**（＋8 条：advise 三档／预算强制不分／split 记标签／predict 无历史拒绝／
predict 只挑过闸臂／audit 记改判／audit 先验恒 ≤1）。唯一挂项是既有的 `timeout terminates descendants…`，与本批无关。

**体量**：SKILL.md 曾顶到 500 行硬限，已把上限表从正文删掉（机制卷 §二 已有同表，属重复），现 **494 行**；
下一次加内容仍须先下沉。

## 1.27.0 — 2026-11-26（有限二叉树：口径未定时自己往下走）

**用户令**：「天明渡 应该有一个现成有限二叉树机制，在这类口径出现而用户没有决策的情况下，
自行继续下去有限的分叉任务，最后都一并交由用户选择。」

**新增** `scripts/forks.py` ＋ `aurora forks` 七个子动作（plan／split／set／list／status／choose／close）：

- 上限写死在代码里：二叉、深 2（≤4 叶）、每卡 3 棵树、每臂 2 轮尝试；越界一律退出码 3 并给 fix。
- 默认臂按 `score_leaf`（过闸 > 告警 > 红，再比尝试／成本／深度）自动挑，`decision.by=crew-default`；
  **两臂都没过闸就不挑**——那题本身没解，交回用户。
- `close` 必打整棵树＋一张选择题，⛔ 收束不等于定案；改判要 `--redo --reason`，留痕不覆盖。
- 树住 `.aurora/tasks/<id>/forks/`，⛔ 不渗进卡账本；动作写 `loop.log`。

**同时**：SKILL.md 首次接入／来源游标两节下沉到 `references/first-run.md`、`references/sources-and-delivery.md`
（原文照录，只留摘要），因新节使行数逼近 500 硬限；现 496 行。

**实测抓的 bug**：深度闸原用 `count(".")` 判层，`"1.1"` 只有一个点被算成第 1 层，第三层照样放行——
已改按段数，并加自检用例。自检 221/222（唯一挂的是既有 `timeout terminates descendants`）。


## 1.26.2 — 2026-11-26（镜像默认开：看不见的日志等于没写）

**用户令**：「把这个航海日志实时打印的特性默认打开。」

**改法**：`1.26.1` 的 stdout 镜像原本要显式 `--log-stdout` 才开——而在豆包这类 GUI harness 里
stderr 是被整条丢掉的，**默认关就等于默认真看不见**，等于什么都没改。现在把默认翻过来：
`mirror = 默认 True`，关法三条 `--no-log-stdout`／`AURORA_LOG_STDOUT=0`／`--quiet`；
`--json` 时仍无条件关（stdout 留给机器读）。`--log-stdout` 这个开关保留，只为兼容既有脚本。

**验证**：真跑 `set_echo(True, True)` 一行日志 → stdout 与 stderr 各出现一次；关镜像后只剩 stderr。
`--version` 1.26.2。


## 1.26.1 — 2026-11-26（豆包当船员通道：接上 harness ＋ 给 GUI 会话补航海日志的出口）

**背景**：这一轮真派了一张卡（爱学伴工作台 P1，假斜体＋死令牌），四席全压在豆包上跑。暴露出两个坑，
都不是代码写错，而是**豆包这两个字没被认出来**。

**① harness 不认识豆包。** `crew assign` 四席全部报「不认识的 harness，无法构造探活命令」——
`_harness_of()` 只认 快照型／relay(:8994)／通用 CLI 宿主／本地 CLI 席。补三处：`_harness_of` 认出
`cli-anything-doubao`（包装脚本名必须字面带这个词，探活按命令首个词认人）；`_build_probe_command`
发最小问；`_landing_from_output` 认豆包回执（只有正文＋「· 用时／后端 applescript」，无 provider/model）
⇒ `("doubao","",has_text)`，`probe_model` 放它走 `landing_unverifiable`（记账放行，不当不可用废席位）。

**② 航海日志在 GUI 会话里看不见。** 根因与 1.25.1 不同：那回是 `run` 没调 `nautical_block()`；
这回是 `log()` 明明每行都打到 stderr（`flush=True`），可**豆包会话只把 stdout 当回执**，
stderr 整条流被丢掉——日志写进了 loop.log、屏幕上一条也没有。修法两条腿：
`--log-stdout`（环境变量 `AURORA_LOG_STDOUT=1` 可常开）让每行镜像一份进 stdout，`--json` 时强制关；
新增 `aurora logs --task <id> --tail N [--since …] [--json]`，只读 `loop.log`／`task.json`，
头部给 `船位／阶段`（stage 三级兜底：task.json → receipt.json → `loop.log` 里 `blocking=` 的收尾行）。
理由：GUI 的 exec 面板天生拿到完整输出才回，**「实时滚动」在这个载体上不可能**，能给的只有「随时能查」。

**验证**：`aurora logs --task wb-typo-p1` 在镜像仓实测输出「船位 stuck · 阶段 blocked:reviews_vote ＋ 末 3 行」，
`--json` 同源；`--version` 1.26.1；selftest 208/209（唯一挂的是既有那条
`timeout terminates descendants in the command process group`，与本轮无关）。

**落地代价（诚实记一笔）**：豆包 CLI 无 `--model`，四席模型只能在 App 的模型档里逐会话手点；
三席评审（Kimi K3.1 Pro 54.34＋15.66／DeepSeek V4.1 Flash／Qwen 4 Max 127.55，平台计数口径）全部 pass，
票面证据链比先前云主机那轮扎实得多——它们真读到了本机 worktree。


## 1.26.0 — 2026-11-25（新增通用 skill 体检入口 verify-skill）

**问题**：天明渡已有 `verify-lite` 校验判据层快照，但手上更多是普通 skill 目录——
外发、打包、交给别人之前要体检的那套八项交付面，判据正本在太玉洞 `delivery_check.py`，
却没有一个统一入口。用户得自己记那串路径，或绕去灯盏糕。

**修法**：新增薄壳 `scripts/check_skill.py`，把 `aurora verify-skill --repo <skill目录>`
转给太玉洞体检器，判据一行不复制（写代码的不批自己）。复用现成的 `PASSTHROUGH`
机制与 `--repo` 约定，注册 `verify-skill`。体检器定位沿用灯盏糕的 `SKILL_AUDIT`
约定：默认找同级太玉洞，显式指空不回落、找不到硬失败退出 2（fail-closed）。
支持 `--report <回执.json>` 与 `--internal`（本机型档，P7/P8/P10 降为按设计不外发）。

**验证**：selftest 加 H 批 5 条（注册／指空 fail-closed／默认定位／非 skill 目录退 3／
透传退出码原样），209/209 全过；端到端 `aurora verify-skill --repo 对鸟外发版` 八项全绿。

## 1.25.1 — 2026-11-25（航海日志终于接到 run：靠岸也有船位／星位／天光）

**问题**：用户反复报「航海日志没显示」。前几轮一直在修 `log()` 的实时回显（探活缓存、心跳语气、
大字段刷屏）——那些都改对了，但都不是根因。根因是：系统里有**两个**都叫「航海日志」的东西，
用户要的是 `nautical_block()` 那块船位／星位／天光语气块，而它**只挂在 `status` 上**（1513 行），
`run` 路径从来没调用过。run 跑完只有「靠岸说明」，没有航海日志块。

**修法**：给 `nautical_block()` 加 `label` 参数（默认 status，run 传 run），标题随之变成
「—— 航海日志 [run] ——」。在 `run_task` 靠岸报告之后、`--json` 分支之前接上同一块：
`save_task` 刚把最终 state/evidence 写回 task.json，读回来喂给 nautical_block，来源账与投递账照 status 取法。
⛔ `--json` 不打（stdout 留给机器）；`--voice plain` 时返回空列表；读不到不报废靠岸。

**验证**：真跑 `run --task hello-aurora --rework`，stdout 在靠岸说明后确实出现完整
「—— 航海日志 [run] ——」（船位/星位/天光/呼号），rc=0。selftest 加 H 批 3 条锁住 label 切换、
plain 返回空、run_task 源码接入点。自检 201 → 204。

## 1.25.0 — 2026-11-25（天明渡补上判据层的验证侧：verify-lite）

**问题**：配套判据库·籁是判据层快照，按它自己的 AGENTS.md ⛔ 不放运行层代码——于是它**没有也不该有**
自检脚本。可它恰恰最需要机判：113 条四段式条目、17 卷计数、中英 README 同步、脱敏边界，
任何一处漂移都是「快照说一套、文件是另一套」。用户点出「验证侧还不够强」，属实。

**新增 `scripts/check_lite.py`（七道机判闸）**：
1. 结构闸：每条必须有「问题/机制/证据/判据/脱敏说明」五段；
2. 编号闸：每条必须有「原编号 §N · 脱敏风险 低/中/高」注释（合并条 §N·§M 亦认）；
3. 计数闸：每卷卷首「本卷 N 条」== 实际条目数；
4. 总量闸：各卷条目之和 == 中英 README 声明总数；
5. 目录闸：中英 README 目录表逐卷条数 == 实际；
6. 脱敏闸：判据正文命中内部项目名/路径/模型名/日期指纹即报（定名卷豁免）；
7. 同步闸：中英 README 声明总数与目录卷集合一致。

**接入**：`aurora.py` 的 PASSTHROUGH 加 `verify-lite`，透传给 check_lite，`--repo` 指向被校验仓。
用法：`python3 scripts/aurora.py --repo <籁仓库> verify-lite`。⛔ 只报不改。

**验证器自身可证伪**：selftest 加 G 批 8 条——干净快照全绿，逐闸注入漂移（删段/非法风险值/
卷首计数不符/内部路径/README 内部项目名/中英总数不一致）确认每道闸真会红，并确认 README 里
合法的快照日期不误报。防止它自己变成「恒 0 的检查器」（籁 §02b 明令禁止的形态）。自检 193 → 201，全绿。

**首跑即抓到真泄露**：验证闸上线第一次跑外发体检就拦下 2 处硬拦——README 中英两版把另一座
未开源内部项目名写进了定名段（`Quojuta`）。已泛化为「同族的另一座塔」，保留「共尾取音」的判据逻辑。
这正是「验证侧不够强」的实证：这条泄露在快照里躺了很久，此前无人机判。

**顺带补数据**：籁里 §2.103、§2.266 两条原有条目缺「脱敏说明」，就地补齐（脱敏风险低、读数通用）。

## 1.24.0 — 2026-11-25（航海日志看得见：探活复用缓存 + 等待也有船在动）

**问题**：换船员后每次 `run` 开头要真跑四个模型探活，实测花 76 秒，屏幕全是
「还在跑，已等 Ns」心跳——用户报「航海日志没有显示」。日志其实在写，只是被探活噪音淹没。

**一、探活结果缓存。** `run` 前的船员闸改用 `probe_cached()`：给四席 command+model 算指纹，
配置没变且 15 分钟内探过就复用，跳过真跑。⛔ 配置一变指纹立刻变，缓存自动失效，
不会拿旧体检结果骗人。实测：第一次 run 真跑写缓存，第三次 run 256 ms 完成（原 76 s）。
缓存写进 `.aurora/crew.json` 的 `probe_cache`（运行时文件，不进版本库）。

**二、等待时也有船在动。** 探活心跳文案从「还在跑，已等 Ns」改成「测深中，已等 Ns（船未搁浅）」——
⛔ 只写船此刻的样子与已等多久，不猜结果、不报裁决。

自检 190 → 193（指纹稳定/变更、缓存命中复用、配置变更失效）。

## 1.23.0 — 2026-11-25（三席换 harness；探活认各自回执；落档不可自证要记不要拦）

**一、三席换人（用户令）。** 大副改 `本地 CLI 席` 的 M3、二副改 `快照型-deepseek-v4.1-flash`、
水手改 `oc-GUI 通道-spark`。实测三席都能跑，但落档姿势各不相同：
- 大副 M3：`本地 CLI 席 exec` 本身 401 派不动（本地AI通道 43 号档 §七），唯一可跑姿势是经
  `:8994` relay 直发 Anthropic Messages。命令用 `AUR_PROMPT` 传 prompt、`python3 -c` 内联调用。
- 二副：快照型 `--model deepseek-v4.1-flash`，落档 `openrouter/deepseek/deepseek-v4.1-flash`。
- 水手：通用 CLI 宿主 `--model GUI 通道一号/spark-x2.6`。

**二、`probe_model` 按 harness 分派。** 旧版只认 快照型 的 `contextSnapshot`——本地 CLI 席 relay 和
通用 CLI 宿主 的回执形状完全不同，会判假阳性或假阴性。新增 `_harness_of()` 按命令内容识别
快照型／relay／通用 CLI 宿主／本地 CLI 席 四路，各自构造探活命令、各自读落档字段（§2.389「答案在哪个字段」）：
- relay：评审命令 print 裸正文（票能被 `extract_assistant_text` 抽到），探活时加 `AUR_PROBE=1`
  多打一行 `__AUR_LANDING__{...}` 供落档核验。
- 通用 CLI 宿主：实测 `--format json` 的流**不带任何模型身份字段** ⇒ 跑通也只标 `landing_unverifiable`，
  ⛔ 不把「命令里写了 --model」当成核过（§2.384）。
- 本地 CLI 席 CLI：探活直说 401 不可用并指向 relay 配方，不真跑。

**三、`landing_unverifiable` 放行但记账。** `needs_reassign` 旧版把所有 `ok:False` 都当「不可用」拦
run。落档不可自证不是不可用——是「跑通了、有正文，但该 harness 不报身份」。现在单列这类：
放行 run、把「不可自证」记进原因列表供上层警告；真不可用（找不到可执行文件等）仍拦。
⛔ 两件事不能混：混了要么废掉能用的席位，要么中假阳性。

**四、`_first_token` 与 relay 探活命令的引号坑。** `_first_token` 旧版 `cmd.split()` 会把
`AUR_PROMPT="含 $PWD 的长串"` 拆碎、把 `$PWD` 当首词 ⇒ 判「找不到可执行文件」。改为先用
`_top_level_quoted_spans` 抠掉引号串再取词。`_build_probe_command` 的 relay 分支同理：正则的
非贪婪匹配会在 prompt 里转义的 `\"`（评审票 JSON）处提前闭合，留下半截垃圾 ⇒ shell 语法错；
改用引号跨度定位 `AUR_PROMPT` 的值，只换它、不动 `python3 -c` 的代码。

自检 184 → 190（新增 6 条：harness 识别、relay 落档标记、通用 CLI 宿主 不可自证、本地 CLI 席 401、
转义引号不截断、不可自证放行/真不可用拦）。`crew probe` 三席落档核实，全链通。

## 1.22.0 — 2026-11-25（跑的时候看得见；票面优先于退出码；静默期也有日志）

**一、`run_command` 重写：流式回显，不再阻塞。** 1.21.0 让 `log()` 回显了，但那只覆盖 aurora
自己说的话。**子进程的输出仍然被 `communicate()` 吞住**——进程跑多久，屏幕就静多久。
2026-11-25 实测：评审席跑 300 秒，屏幕上 300 秒一个字都没有，人以为卡死了；而 `loop.log`
事后看内容完整。**「日志写进文件」不等于「看得见」**。现在起读线程逐行读 stdout，
每行立刻打到 stderr 并 flush，只留尾部 8000 字进缓冲区；回显带阶段前缀（`│review ...`），
长滚动里分得清谁在说。⛔ 不用 `select`（Windows 上不能用于管道）。`AURORA_ECHO=0` 可关。

**二、评审阶段有自己的时间预算。** 同一次实跑里，实现 102 秒过，评审 300 秒被杀 ⇒ 记成
`review=fail`。这不是「评审不合格」，是「评审没跑完」。新增 `review_timeout_seconds`，
缺省取 `timeout_seconds` 的 **3 倍**；`review`／`acceptance_review`／`panel` 三个阶段都走它。
⛔ 「慢」与「不合格」是两件事，混在一起就会把好产物判死。

**三、角色名模糊解析（`crew_resolve.py`）。** 用户不必记 `provider/model` 全名，也不必拼命令。
`aurora crew assign --say "船长用 gemini" --say "大副随便"` 就行。内化自本地AI通道 38／45 号档三条判据：
①**在册 ≠ 可调**（清单里有名字不代表现在能派，真落档只认回执 `contextSnapshot`）；
②**旧 id 漂移**（`longcat-2.5-preview-free` 已改名 `longcat-2.5-free`，给提示不判死）；
③**静默回退**（有的桥对不可用模型回 `ok:true` 但落档不是你要的，所以必须比对 provider/modelId）。
`--dry-run` 只把「我读成了什么」摆出来，不落盘不探活。

**四、harness 检测与模型推荐（`crew_harness.py`）。** 用户通常只装一个 harness，他说的模型名
是那个 harness 里的。新增 `aurora crew models [--role captain]`：认当前 harness（PATH + 环境变量）、
现取该 harness 的模型清单（快照型 对未知模型名会把整张表吐在报错里——不需要额外命令、不需要登录态）、
按角色给推荐（评审席偏强推理档，实现器偏快档）。⛔ 只给候选，不判可用；**清单外的名字照样能填**。
交互选角也改了：先报「你手上有什么」，模型那一栏可以填编号、填名字、说「随便」，或直接回车自己拼命令。

**五、`_build_probe_command` 修引号截断。** 旧版只找第一个 `"` 再找配对，任务串里若含 JSON 示例
（`{"verdict":"pass|fail"}`），配对会在内嵌引号处提前断开，替换出一段被截断的命令 ⇒ 探活回
「无输出」⇒ 好模型被判死。现在扫出所有**顶层**引号串，取最长的那个当任务串。

**六、票面优先于退出码（第五层假阳性，也是第一层假阴性）。** 旧版只在退出码 0 时才去读评审票。
但 `快照型 run` 的退出码是它自己的约定（2 = 有工具调用失败或被拦），跟「评审席判了什么」无关。
2026-11-25 实测：gemini 船长逐条核了 7 项 acceptance、跑了夹具、末行明确 `{"verdict":"pass"}`，
而 快照型 退 2 ⇒ 票被丢掉 ⇒ 记成 `review=fail` ⇒ **好产物被判死**。
前四层都是「没跑被读成通过」，这一层反过来是「跑了且通过被读成没通过」。
现在无条件读票；退出码只在没读到票时区分三种情形：`reviewer_timeout`（没跑完，不是不同意）、
`no_matching_vote`（跑完了但没说票）、`command_failed`（真起不来）。

**七、长输出头尾都留（`smart_keep`）。** `<exe> run --json` 的输出顺序是「正文在前、
contextSnapshot 在后」，而旧版 `output[-8000:]` 只留尾部 ⇒ 评审席说了什么被 token 统计整段挤掉，
账本里只剩 `"inputTokens": 18401` 这类数字。**评审的理由比它的 token 数重要得多。**
现在头留 60%、尾留 40%，中间插一行说明截了多少字。

**八、静默期也有日志（用户令）。** 光流式回显不够——子进程自己也可能几十秒不吐一个字（模型在想）。
新增心跳线程：静默超过 `SILENCE_TICK`（默认 45 秒，`AURORA_SILENCE_TICK` 可调）就吐一条。
内容两类：① 沿途风景（复用 ATMOSPHERE 池）；② **阻塞本身变成日志**——迷雾打转、海带缠桨、
锚链卡住、搁浅等潮。⛔ 这一层只写「船此刻的样子」，不写「任务失败」「判据不过」——
那是裁决层的事，日志层抢着下结论就会变成假信号（§2.385 同族）。

**九、自检 164 → 184。** 新增 20 例：随口说解析、随便给候选、旧 id 漂移提示、生成命令无裸引号、
探活替换抗内嵌引号、harness 检测、长命令边跑边回显、评审单独预算、长输出头尾都留、
静默期吐日志、阻塞日志不抢裁决层的活、正文从 JSON 信封里取出、无正文时报 error、
普通输出不被当信封拆、抽取先于截断。

**十、正文抽取（第六层，2026-11-25 实跑抓到）。** `<exe> run --json` 的顶层字段是
`{ok, status, prompt, cwd, threadId, runId, durationMs, assistantText, events, segments,
contextSnapshot, error}`——**模型说的话在 `assistantText`**，而 `contextSnapshot` 一个字段
就占整个 JSON 的 **96%**（实测 200,714 字里 147,897 字）。前五层一直在修「怎么截这段
JSON」，可**根本没打开装答案的那个字段**：头尾都留，留下的全是 lane 清单和 token 账，
评审正文一个字也进不了账本。新增 `extract_assistant_text()`：整段是 JSON 就取
`assistantText`；没有正文就把 `error` 捞出来（⛔ 不让人对着空账本猜）；不是 JSON 就原样
返回（⛔ 不把普通命令输出当信封拆）。原始 JSON 另存 `raw_output`，事后可核。
**教训：先确认答案在哪个字段，再谈怎么截。截断策略救不了没读对的字段。**

**十一、孤儿态可续跑（真 bug）。** 进程被外部 kill（Ctrl-C、`pkill`、机器休眠）后，卡会停在
`fixing`／`implementing`／`reviewing`／`testing`／`building` 这类「正在跑」的中间态，
而 `--resume` 只认 `stuck` ⇒ **这张卡永久卡死**：`run` 说「只有 pending 可进」，`resume` 说
「不是 stuck」，人只能去改 `task.json`——那正是本件明令禁止的绕过。现在 `--resume` 接受
中间态并明说「上一轮在 X 被中断，不是 stuck」。另：`--rework` 可越过 `ready_to_commit`
（它的语义就是「丢掉旧 worktree 重来」，⛔ 不该被「你还没签字」拦住；裸 `--resume` 仍拒）。

**十二、心跳取状态的路径写错过。** `_record_getter()` 原读 `.aurora/state.json`，实际状态在
`.aurora/tasks/<id>/task.json` ⇒ 心跳永远拿不到 state，`blocked_line()` 恒返回 None，
**日志层静默失效且不报错**。现在按 `AURORA_TASK_DIR/task.json` → `.aurora/state.json` 顺序找。

**十三、第七层：抽取必须发生在截断之前。** 第六层加了 `extract_assistant_text()`，但接在
`run_command` 的 `smart_keep()` **之后**——信封已经被截成残片，`json.loads` 必然失败，
正文永远抽不出来。两层修复互相抵消。新增 `finish_output()`：先按字段抽正文，再决定落账
截多长；原始信封另存 `raw_output`。

**十四、第八层：滚动缓冲从头部丢行，信封开头不在手里。** `run_command` 的缓冲上限原是
`keep*2 = 16,000` 字，超了就 `buf.pop(0)` 从头部丢。200 KB 的 JSON 信封进来后，开头
`{"ok": ...` 早被扔掉，日志从 `"contentPreview"` 起头——**抽取函数再正确也没用**。
现在上限按真实信封量级设 8 MB，真超了才丢头并把字数记进 `dropped_head_chars`（⛔ 不静默丢）。
**教训：查这类问题先看输入的首字节，再看函数。**

**十五、第九层：额度耗尽不是评审不同意。** 八层修完后再发船，评审日志从 6,128 字节的
token 账变成 138 字节的一句话：`error: Manual model weekly limit reached. It resets in
about 4d 15h.`——**评审席根本没启动**，产物从头到尾没被审过。旧代码把它记成
`review=fail`，`escalation` 报 `review_contradicts_tests`，把人引向「改代码」而不是
「换席／等重置」。新增 `_is_reviewer_unavailable()`：额度／鉴权／模型忙／模型不存在
单独记 `reviewer_unavailable`，⛔ 不复用 `command_failed`。**信号没错，标签错了；
标签错了比信号丢了更坏——丢了人会去查，错了人会照着改。**

**实测处置**：`aurora crew probe` 三席里只有 captain（`gemini-4-hydrogen`）不可用，
报 `Manual model weekly limit reached. It resets in about 4d 15h.`；sailor
（`deepseek-v4.1-flash`）与 mate（`Qwen3.6-35B-A3B`）均 ✓。⛔ 船长是用户指定的角色，
不擅自换席——正确处置是等重置或由用户改派，而不是改产品代码。

### 十六、第十层：日志在打，但被上下文刷屏埋了

用户说「看不到航海日志」——日志其实在打、也在对的流里，`resume`／`attempt`／`result` 全在文件里，只是每条之间夹着 `│implement "content": "…226,296 字…"`、`│fix "description": "…几百字…"` 这类上下文快照字段，几十条连着刷，进度行被推到几十屏外。前一轮折叠规则只认 `content`／`contentPreview`，漏了 skill 清单的 `description`——同一个坑换个字段名又踩一次。

- `_JSON_BULK_CONTENT_KEYS` 扩到全部实际变体：`content`／`contentPreview`／`description`／`body`／`text`／`value`／`source`／`snippet`／`prompt`／`assistantText`／`contextSnapshot`／`segments`／`events`／`messages`。
- 折叠按「是喂给模型的上下文，还是判定者说的话」分类，⛔ 不按长度猜；裁决键 `verdict`／`reason`／`status`／`ok`／`error`／`exit` 照显。
- 折叠打「已略 N 行」计数，⛔ 不静默吞。
- 自检加 h19 断言（bulk 折叠、verdict/reason 照显）→ 182/182。

**实测处置**：船长换 `快照型-auto`（`--model auto`，Roost 自动路由，实跑落档 wandb/Qwen3.6-35B-A3B）。卡集源 `.aurora/tasks.json` 与单卡状态文件的 `review_commands`／`reviewer_ids` 都从 `captain-gemini` 改成 `captain-auto`——之前只改了后者，`--rework` 从卡集源读命令，所以第一轮仍用限额的 gemini。三席探活全 ✓；重跑船 `review=pass goal=pass`、`state=ready_to_commit`，评审票 `captain-auto` 给了 7 项 acceptance 逐条实测的实质理由，不是限额也不是空票。货在 worktree，未 commit。


### 十七、靠岸说明：证据齐了还得有人讲成人话

用户令：货到岸时不能只问「要不要交」——那样人一定会回头再问「天明渡干了什么、现在这版什么情况」。回执 `receipt.json` 里其实什么都有（任务描述、4 个改动文件、build/test/review/goal 全 PASS、评审票原文、检视命令），只是没人把它们聚成一段能读的话。

- 新增 `arrival_report(receipt, task)`：`ready_to_commit` 时自动打四件事——这趟做什么、改了哪些文件（逐条列）、各闸结果＋评审票原文、可直接敲的 `diff/status/commit` 检视命令。
- 报告同时落盘 `evidence/arrival.md`，⛔ 不只在终端一闪而过；⛔ 只读回执、不替人签字。
- 长描述截首句、全文指向 result.md——⛔ 别把 400 字判据基准砸到靠岸屏上（第十层的刷屏坑）。
- 自检加 h20（2 例）→ 184/184。

**第九层补漏（legacy_all 分支）**：`_is_reviewer_unavailable()` 此前只在 majority 分支生效；本卡是 `legacy_all`，额度耗尽仍被 `all(result.ok)` 记成普通 `review=fail`，消耗预算、触发仲裁假象。现在 legacy_all 也识别，写进回执 `review_unavailable`，`status` 在 stuck 时直说「评审席没跑，去换席或等重置，⛔ 别改代码」，靠岸报告也标注不可用席。

配套判据库 §2.393 落盘（证据齐了不等于交付了），全库 393 条，五闸全绿。


## 1.21.0 — 2026-11-25（看得见它在跑；评审席必须能读能跑；文档回到 500 行内）

**一、运行期实时航海日志。** 以前 `run` 一张卡全程静默，只有跑完才吐一行摘要——人坐在那儿
不知道它在干什么、是不是卡死了、卡在哪一步。日志写进 `loop.log` 不等于「看得见」。
现在 `log()` 每行同时打到 **stderr**（`flush=True`），终端里就是一条滚动的航海日志；
收尾的 `result <state>` 另打一份到 **stdout**（那是命令的返回值，不是过程噪音，CI 与 `| tail` 只收 stdout）。
`--json` 自动关回显（stdout 要留给 JSON），`--quiet` 显式关。`section()` 加 `flush`，
否则段头与日志两个流各自缓冲，会出现「日志先滚完、段头最后才冒出来」的错序（实测踩到）。

**二、评审席必须能读能跑（第三层假阳性）。** `--mode ask` 的评审席没有读文件与跑命令的工具，
它只能说「我看不到，不能判」——但进程退出码是 0，`legacy_all` 把「进程退出了」读成「评审通过了」。
2026-11-25 实测：gemini 船长在 ask 模式下明确判 `fail`（「Ask mode 无读取与执行工具」），
天明渡却记 `review=pass`。现在 `probe_review_capability()` 拦三种情况：`--mode ask` ⇒ 拒；
没写 `--mode` ⇒ 拒（默认档未必带工具）；`--mode agents`／`plan` ⇒ 过。
`probe_role()` 把角色名传进 slot 副本，只有 `captain`／`mate`／`second_mate` 走这条闸。
改完船长重跑：逐条核了 7 项 acceptance、自己跑夹具、末行给 `verdict: pass`——这才是真票。

**三、P7 闸补内容扫描。** 第一版只查文件名（`mcp.json`／`.快照型`），漏了「内容里的宿主残留」。
外发件里出现本机绝对路径或宿主配置根，等于把写作者的机器布局带出去——对读者无用，对作者是泄露。
新增 `scan_host_leaks()`：扫解包后的文本文件，抓 `/Users/<名>/`、`/home/<名>/`、`C:\Users\<名>`、
`~/.{orca,dsh,copilot,codex,claude,config/通用 CLI 宿主}/`。判据是「泄露了写作者的机器布局」而不是
「出现了斜杠路径」，所以 `/Users/someone/`（测试反例占位符）、`<配置根>`（通用示例）不算；
`scripts/hooks/install.py`（用法示例）与本闸自身（正则字面量，自指）进白名单。
首跑抓出 4 处，其中 `CHANGELOG.md` 的绝对主路径与 `triggers-and-hooks.md` 的五条宿主配置根是真泄露，已改。

**四、文档口径与代码对齐（六条，全部核过正本）。**
- `SKILL.md` 规则 13 与自检清单还写「裸 `--resume` 会被 `acceptance_changed` 拒」，
  但 `aurora.py` 早已改成「自动按新标准重来」。三处统一。
- 规则 11 的「缺证据等同失败（含声明了 `goal` 却没给 `goal_check`）」与 L365／L499 自相矛盾。
  改成：必需证据（build／test／review）缺 ⇒ 失败；可选证据（`goal_check`）缺 ⇒ 记警告、不停 `stuck`。
- 展示层三处比喻盖住了账本语义：`伤处`→`停点`、`测深 … 没有一处读数异常`→`来源账 … 0 个待重试`、
  `信旗`→`投递账`（并写明「调用者报告，未独立核实」）。

**五、SKILL.md 627 → 494 行。** 超 500 硬上限且五类本质一条都没有，立不了 BULK-EXCEPTION，
只能拆。三块下沉到 `references/`：`voice.md`（语气层与彩蛋细则，41 行）、`dx.md`（DX 档坑表）、
`card-fields.md`（全部字段、默认值、五个坑）。SKILL.md 留指针＋热路径要点。
ASCII 状态图 49 行压成 25 行（语义不丢），日常命令清单压掉逐行注释。

**六、README 自检数 158/158 → 161/161。** 自检实跑 161 例。

## 1.20.0 — 2026-11-25（浙南口气：一半的卡带乡音）

新增 `references/浙南沿海用语.md`：温州（兼及浙南沿海）常用、别的中文使用者也能读懂的一小套词——
天时（`天光`／`日昼`／`黄昏`／`接力`／`明朝`／`旧年`）、海与岸（`岙`／`涂`／`埠头`／`山头`／`水口`）、
干活（`候潮`／`涨水`／`退水`／`平潮`／`起流头`／`讨海`／`船老大`／`老轨`／`引水`／`缆`／`索`）、
老话（`初一十五两头潮`／`潮涨吃鲜潮落点咸`／`行船不等爸`／`驶船全靠四边风`）、物产与口气，附示例与出处。

接线：`LOCAL_VOICE_CHANCE = 500`，`local_voice(record, evidence)` 按 `task_id` 确定性掷骰，
**一半的卡**在中文提示词里多拿到一段词表；另一半不带。尺度写死：一句里这类词不超过两个、不整段方言化、
不注音、不写「用温州话讲就是」这类注解；`LOCAL_BAN`（`娒`／`老安`／`恁`／`箇`／`渠`／方言注音）在写入端拒。
英文版（`--lang en`）不要求这一层。
本版同时落地的还有船员选角与探活（`crew assign`／`crew reset`，见 `首航问话.md`），两批同记 1.20.0。

自检 151 → 158：半数的卡拿到浙南口气且英文版从不出现；拿到的那一半提示词里带词表与两条尺度；
方言记音被拒、正经的浙南口气能过。示例五句过 `fluensand check --no-learn`。

## 1.19.1 — 2026-11-25（他船：记录员的反应与「不许当专家」）

「遇见的船」这一格改了写法，三层池（常规他船、异代船、未来器物）全部重写：

- **写形状，不点船型名**。记录员不是船史专家：先写几道桅、帆怎么挂、底平不平、吃水多深、有没有烟囱、
  船头有没有画眼睛，再犹豫地猜一句「像是……」「不知道该叫什么」。校验端新增 `SHIP_NAME_BAN`
  （福船／沙船／广船／鸟船／飞剪船／盖伦／卡拉维尔／克拉克帆船），写出来会被拒并给出改法。
- **带记录员自己的反应**。惊讶、发愣、迷惑、看久了发晕、不确定那是不是船，全部用一个手上小动作带出来：
  揉了揉眼睛、笔停在半空、写完又划掉、数了两遍没数清、合上本子又打开。⛔ 不堆感叹号（`!`／`！` 入 `SLOT_BAN`）。
- **未来器物连「是不是船」都不许断定**：写「我不确定那算不算船」「不知道该记在天气还是船」。
- 中英提示词同步改写（英文版同样禁 junk／clipper／galleon 直接点名，改成读形状再猜）。
- 自检 148 → 151：三层池每句都带反应且无船型名；点名船型被拒并给改法、写形状＋迟疑的能过、
  感叹号被拒；两版提示词都交代了「你不是船史专家」。

## 1.19.0 — 2026-11-25（时代带、跨文明他船、朔门古港）

**① 时代带。** 本船从「蒸汽时代及以后」改成漂在 **1912–1999** 的四段（民国早年／民国后期／战后／末年），
船型、动力、助航设备随段走；`era` 可由卡指定，不给就按 `task_id` 确定性抽。**单任务内强制自洽**，换卡才换船。
`天光` 行与 `船位` 锚点带 `era=`；自检确认同卡稳定、卡上指定优先。

**② 他船跨文明（时空交错彩蛋）。** 「遇见的船」允许跨整个海洋文明史，以中国近海能出现的为多：
福船、沙船、广船、飞剪船、盖伦、招商局与日清汽船；每千次另有约 140 次异代船、约 20 次未来器物
（贴水滑行、无桅无烟、形状不合流体力学）。只写「看见」：不靠近、不回应、不给读数、不改航向。
提示词把这条边界写死了。

**③ 朔门古港层。** 内化温州朔门古港与温州港史（8 座宋代码头、宋代福船沉船与水密隔舱、数十吨龙泉窑瓷片、
瓷片填路、木石组合锚、江心屿双塔航标；1877 开埠、瓯海关、康吉号、1884 招商局浮码头），
落成 8 句固定池，每千次约 **150**（彩蛋里给得最足的一路）。⛔ 不解释年代、不写伤亡与打捞。
底本与来源见 `references/朔门古港.md`，全部句子过 `fluensand check --no-learn`。

自检 146 → **148/148**（时代带稳定与指定优先、朔门出现率与提示词覆盖）。

## 1.18.0 — 2026-11-25（英文版与威妥玛）

风物彩蛋加 `--lang en`：提示词、校验、落盘全走英文，地名一律**威妥玛式／当时通行写法**
（Wenchow、Chekiang、Tungt'ou、T'aichou、Chusan、Sheng-ssu、Hangchow Bay、the Yangtze、Woosung、the Whangpoo），
拼音写法（Wenzhou／Zhejiang／Zhoushan……）在写入端直接拒，并给出正字。英文句进 `evidence/atmosphere.en.txt`，
显示为 `旁白 … [atmosphere.en]`；中文句优先，没中文才显示英文。英文另有 120 字上限与一套英文禁词。

## 1.17.0 — 2026-11-25（开放式彩蛋批）

**① 风物彩蛋（可现场写）。** 航海日志加一行「旁白」，写这条航线上真有的东西：风景／他船／天气／海物。
新增 `atmosphere` 子命令：`--task` 打印填好船位／季节／昼夜／状态的提示词，`--set` 写一句，`--clear` 撤，
`--slot anomaly` 写异象。存 `evidence/atmosphere.txt`／`anomaly.txt`；没有或没过校验就回落固定池（风物 16 句、异象 8 句）。
写入端校验 `SLOT_BAN`：不写故障、不写天气危害、不写怪物、不报状态名；拒了给禁词与 fix。
异象另加一条：必须含「读数／记录／笔迹／钟／海图／回波／日志」之一——只许换词，不许升级成怪物。

**② 触发仍是确定性掷骰。** 风物：中途约 12%、靠泊约 8%、搁浅不放；`AURORA_ATMOSPHERE=always|never` 强制开关。
同一张卡同一状态永远同一结果（现场写的除外——那句是人写的，写了就一直显示）。

**③ 文档。** 新增 `references/彩蛋提示词.md`：身份、四方向素材（含这条线上真有的鱼贝海兽与同时代船只）、
硬规矩、异象层分工的理由、接口说明。

自检 140 → **144/144**（提示词成形、现场写可入可拒、只在显示层且认开关、异象必须落在对不上的记录）。

## 1.16.0 — 2026-11-25（真值锚点与段头推广批）

**① 每行加真值锚点。** 航海日志的每一行结尾挂方括号，放的就是正经行里的那个字段：`船位 31.2°N 靠泊上海港 [state=committed]`、
`星位 北极星约 31° 高 [lat=31.2]`、`天光 … [day|night]`、`触礁 … [reason=attempts_exhausted]`、`伤处 tests_fail [stage=tests_fail]`、
`异象 … [anomaly]`、`测深 … [sources=N stale=M]`、`信旗 … [confirmed=N maybe=M not_sent=K]`。
看不懂隐喻的人照锚点就能对上状态；⛔ 锚点不许携带正经行里没有的值，⛔ `--json`／`--plain` 里不出现。

**② 「—— 航海日志 ——」这块留下，还推广到别的环节。** 新段头：`发船 [run]`、`货单 [diff]`、`入港 [commit]`（顺带给 commit 补一句人话）、
`来源账 [sources]`、`信旗 [deliver]`；`deliver` 的状态行也带 `[confirmed|maybe|not_sent]`。总览从「N 张卡」改成段头＋一句航段描述，不再重复计数。

自检 137 → **140/140**（锚点存在、锚点不泄进 `--plain`／`--json`、其他环节段头且 plain 时不加）。

## 1.15.0 — 2026-11-25（彩蛋与语气改写批）

语气层照 `浮沙言` 过了一遍：表头不再解释自己（「真航段，隐喻只借形态」这类注释删掉），
句子改到 no-套话 的读法，全部 35 句过 `fluensand check` 一条没拦。
另外给航路埋了克苏鲁彩蛋。自检 133 → **137/137**。

**① 改写。** 状态与呼号重排：`pending` 瓯江口外等潮、`implementing` 洞头洋到台州湾主机全速、
`testing` 台州湾外过测深线、`reviewing` 舟山渔场瞭望报灯、`ready_to_commit` 吴淞口外等引航、
`committed` 靠泊、`stuck` 航道中途抛锚待援；风险条目同步换掉口号式的写法。

**② 克苏鲁彩蛋。** 航程中途 4%、搁浅与各类失败 22% 会多一行「异象」。写法按洛夫克拉夫特：
不写「怪物长什么样」，只给对不上的读数、没记过的笔迹、只有值班员听见的叩击——不可名状的是**记录本身出了偏差**。

**③ 确定性。** seed ＝ `task_id＋state＋停因` 的哈希，同一张卡同一状态永远同一句，⛔ 不用随机数。
只在显示层：`--json`／`--plain`／回执／`result.md` 里一个字没有。`AURORA_CTHULHU=always|never` 强制开关。

**④ 验收加四条**：表头不再自带说明／同卡两次异象一致／`always` 必有而 `never` 必无／不泄进 `--json` 与 `--plain`。

## 1.14.0 — 2026-11-25（executor 契约批）

把「在哪跑」和「怎么算过」分成两层：新增 `scripts/executor.py`，只做四件事——`spawn`／`read`／`collect`／`kill`；
卡、预算、超时、硬门、票决、回执仍归 `aurora.py`。local 实现先落地，主循环行为不变（自检 133/133）。

**① 事件账本。** 每跑一段落一条 JSONL 事件（`seq` 账本自推、`kind` 只认七种、`tail` ≤4 KiB、完整日志落 `<task>/logs/`）。
它是旁路：写失败只记一行 `event log failed`，⛔ 顶掉裁决。

**② resume-brief。** `stuck` 时随回执写 `<task>/resume-brief.json`，八字段固定；读不到的留 `null`，⛔ 编数。

**③ 不变量靠测试守。** `executor.py --self-test` E1–E8：seq 无洞、tail 有界、未知 kind 拒、卡指纹只认卡本身、
改卡后 `collect` 必报 `card_changed`、超时仍留 handle、brief 字段齐。

**④ 缺口。** ssh／deskfleet 两种实现未接（远端与账号还不具备）；`SKILL.md` 564 行已硬超限，
本轮未再加行，下沉留到下一批。

## 1.13.0 — 2026-11-25（独立性与语气批）

起因是用户的一个真实问题：只有一两个模型的人，能不能靠「不断开无上下文的子会话」拿到评审独立性？
结论写死进代码：**能拿到隔离，拿不到独立**。默认档一个字没改，新增的两档各自把话说在前面。自检 126 → **133/133**。

**① `independence_policy` 三档。**
`cross_vendor`（默认，原行为不变：同源票作废 `same_source_as_sailor`）；
`multi_session`（同厂商票有效但打标 `same_vendor`，放行判据改成**全票一致** `review_not_unanimous_same_vendor`——同厂商一致性会虚高，2/3 太松）；
`single_model_serial`（单模型串行，票只进回执与 `result.md`、⛔ 不进裁决，不设 `blocked_reason`）。
形状闸：声明后两档却不给 `reviewer_models` 或 `sailor_model` ⇒ `init` 直接拒，⛔ 不许「声明放宽、实际不校验」。

**② 回执与 `result.md` 必须把边界说在人看得见的地方。**
回执新增 `independence: {policy, level, same_vendor_seats, advisory}`；`result.md` 按档位写三种声明
（`same_vendor` / `advisory_single_model` / `undeclared`），其中 `same_vendor` 明写「本卡放行不含跨厂商证据」。
票面与 `ledger.review_votes` 每票带 `independence`，⛔ 不靠记忆里那句「应该没问题」。

**③ `status` 的航海日志（显示层）。**
借温州→上海真航段讲进度：瓯江口候潮 → 洞头洋／台州湾 → 台州湾外过测深线 → 舟山渔场瞭望 → 吴淞口等引航 → 靠泊；
纬度 `28.0°N—31.2°N` 就是航程。⛔ 只加不换：状态名、数字、下一步命令原样成行，`--json` 不受影响，`--plain` 关掉。

**④ 验收加七条机械断言**：默认档回归保护／`multi_session` 全票一致才放行且票与回执打标／有分歧即拦／
回执写明不是独立评审／`single_model_serial` 只作建议／不给模型二元组 init 即拒／`--plain` 只去掉语气块。

## 1.12.0 — 2026-11-25（记账批）

起因是一段外部判读（B 站 `BV1PX1wzyE7P`，Anthropic《Building effective agent automations》的正片讲解＋博客原文）：定时／长程 agent 出错很少是「模型不会做」，多半是三件记账事故——用固定时间窗代替「上次读到哪」、外部动作没确认就记成完成、用户规则读不到就退回默认值。本批把这三条做成机械件，**⛔ 不加新裁决**：三样都只是账，不进 `ready` 合取。自检 117 → **126/126**，原 117 条一条没删。

**① 来源游标 `sources` ＋ `sources` 子命令。**
卡可声明 `sources: [{name, cursor?}]`；运行态游标落 `.aurora/tasks/<id>/sources.json`（与卡集声明按名字合并，名字以卡集为准）。`sources --ok NAME=CURSOR` 推进并清 `last_fail`，`sources --fail NAME` **只记 `last_fail`、游标不动**——「没读到」不许被记成「今天没有新内容」。`run` 开跑前把读不到的来源点名到 stderr 与 `loop.log`。游标同时以 JSON 注入 `$AURORA_SOURCES`，由卡上的命令自己解释格式；⛔ 本件不替它读、不设重叠窗口。

**② 投递三态 `deliver`。**
`deliver --status confirmed|maybe|not_sent --key <幂等键>` 落 `evidence/delivery.json`：`confirmed` 幂等（同 key 第二次不重复记），`maybe` 表示结果不明、进度既不前进也不回退，`not_sent` 留在运行记录里等人处理。`status --task` 打计数并点名待核项，回执里多 `delivery_pending`。⛔ 不改 `state`、⛔ 不进裁决。

**③ 用户规则读不到就停（范围限定版）。**
`allowed_paths`／`protected_paths` 必须是「非空字符串列表」（空串会让 `is_within` 静默全拦）；卡内副本 `task.json` 存在却解析不了 ⇒ `run` 停 `hard_gate_unreadable`（退出码 8），⛔ 不退回默认值。同时明确二分：**用户规则硬停、可选字段宽容**（`goal` 缺 `goal_check` 仍只是警告）。⚠️ 不采纳原方案里「任何偏好读不到就全停」——那会让夜间批次大量报废。

**④ 验收加六条机械断言**：`--fail` 不动游标／`--ok` 推进并清 `last_fail`／未声明来源被拒且不落盘／游标真的进 `$AURORA_SOURCES`／`maybe` 进「待核」且 `confirmed` 幂等／卡内副本坏掉即停。

> ⚠️ 本批同时把 2026-11-24 的 `d5da0ea0`「四件正本回植」误伤修回来：那次回植把 1.11.0 的交接批整段覆盖成更旧的镜像版（`--portable`／`$AURORA_FORBIDDEN`／同组活卡／陈旧读数全丢，自检掉回 109）。已按 `5c8d4ec8` 恢复 1.11.0 再叠加本批；`.github/workflows/selftest.yml`、`.gitignore`、`docs/cover.jpg` 这些回植带来的新增件保留。

## 1.11.0 — 2026-11-24（交接批）

起因是一段外部判读（B 站 `BV1BJyDzqEdX`，云八云《Hermes Agent 为何不再适合我？》＋其 60 条评论）：**该成长的是你的系统，不是某个 agent**——他给的四件套是「程序／手册／规则／任务状态」，换 agent 时能接着干的只有第四件。本件本来就是那一件，所以这一批不加新裁决，只补「状态真的可搬、可看、不撞车」的四条。自检 109 → **117/117**，原 109 条一条没删。

**A1 · 可移植性从「说法」变成可查的数。**
新增 `aurora status --portable`：扫 `.aurora/tasks.json` 与每张卡的 `task.json`，把卡里的绝对路径与 `~/` 点名（同一条禁忌路径在卡集与卡副本里重复出现只报一次）。只有 `worktree`／`branch` 这类**机器本地状态**豁免——worktree 本来就在本机盘上，换机器失效是正常的。⛔ 审计不是门禁：`run` 不会因它拒跑，老仓库照常能用。
`status --task <id>` 末尾加一行「交接」：卡在 `.aurora/tasks/<id>/`、跟着仓库走、换 agent 先读 `status --json`。

**A2 · 同组活卡跨进程也能被说出来。**
`resource_group` 的串行原本只在**同一个并行器进程内**有效（SKILL 里自认过：两个并行器同开各持自己的锁）。现在 `run` 在花钱前、建 worktree 前探一次 `.lock`：同组里活着的卡（在跑或锁被别的进程持有）打一行 stderr 警告并记 `loop.log`。⛔ 只警告不拒——两卡可能只是共享一个本地库，并非同一份资源。`status` 也列出 `resource_group` 有多卡的组（只读状态，不探锁、不创建锁文件）。

**A3 · `forbidden`：把「方向不许擅自决定」递到手边。**
卡加可选字段 `forbidden`（非空字符串列表），一条一行原样注入 `$AURORA_FORBIDDEN` 给 implement／fix／build／test／review／goal 全部阶段。它回答的是「换目录／加依赖／换域名／换字体」那一类**选择**——本件不检测、不解析、不进裁决，写卡的人把禁令写在卡上，评审命令自己判。校验只验形状（非空列表、每条非空字符串）。

**A4 · 陈旧卡与存储体积有读数。**
`status`（不给 `--task` 时）对 `ready_to_commit`／`stuck` 且 `updated_at` 超过 `--stale-days`（默认 7，`0` 关掉）的卡加「陈旧 N 天没动」标记，并打印 `.aurora` 目录占用。⛔ 两件都只显示：不改 `state`、不改 `updated_at`、不进裁决。

**D6 · 能力边界补一条「全局副作用」。**
白名单是 worktree 路径层，`pip install --user`、往 `~/` 再下一份浏览器、改宿主解释器、写 `/usr/local` 都**不在这一层**：不触发 `outside_allowlist`、不改指纹、零观测。SKILL.md 的能力边界里写明，并指出对策只能写在卡上（venv／容器／`PYTHONNOUSERSITE`），本件不替你拦。

## 1.10.0 — 2026-11-24（闸门与身份批）

四条真缺口，全部带判据。自检 91 → **109/109**（新增 18 条，原 91 条一条没删）。

**D1 · 成本闸从「入口查一次」改成「逐轮判」。**
此前 `cost_ceiling` 只在 `run_task` 入口查一次，且并行器一律传 `--cost 0`——等于成本闸一直开着。现在：每轮开始前查账本累计花费，超了**这一轮不启动**（`blocked_reason=cost_ceiling`，账本记 `skipped_reason`，退出码 2）；累计花费记在 `.aurora/tasks/<id>/ledger.json`，跨进程有效；并行器不再传 `--cost 0`（那等于把未知写成 0），改为按卡自身上限挡，卡没写正数上限直接拒启（`cost_ceiling_unset`，exit 4）。
**残留缺口**：花费来自实现器自报，可以撒谎——所以它是预算闸，不是审计。

**D2 · 尝试次数跨进程记账。**
此前 `attempts = []` 是进程内变量，每次 `--resume` 从零数，`max_attempts` 只管得住第一次那一轮。现在账本记 `episodes` 与累计 attempts，`--resume` 接着数；用尽则拒（`skipped_reason=max_attempts`，exit 5）。
**换段只有三种来由**：换卡集重开、人改了验收标准、人明确 `--rework`——每种都写进 `ledger.episodes` 并打日志；**裸 `--resume` 不换段**。累计花费不随换段清零（上限是这张卡的）。账本写入走临时文件 + `os.replace` 原子换名，SIGKILL 中途仍留合法 JSON。

**D3 · `clean` 遇到脏 worktree 不删。**
此前 `git worktree remove` 不带 `--force`，git 自己会拒删，但只抛 stderr，不给人文件清单和选项。现在：打印未提交文件清单、退出码 **10**、worktree 与分支原样保留，并给出两条出路（先 stash/commit，或 `--force` 交互确认丢弃）。`--force` 单独不够——必须在交互终端输入 `yes`；非交互（stdin 不是 tty）一律不动盘。干净 worktree 照常回收。

**D5 · 评审票的身份机械校验。**
此前「评审席与实现器是否真由不同模型执行」只靠卡片配置约定，无机械验身份。现在四件：
1. **`MODEL=` 首行自证**（借自「九山书会Sodalitas」第 5 次事故：`--model X` 实测会被静默忽略，不报错、内容正常、实际换了档）。卡片置 `require_model_selfreport: true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明——这条口径写在代码注释里。
2. **provider + model 二元组同源检测**：`reviewer_models` 与 `sailor_model` 完全相同的那票作废（同源自评不算独立评审）。缺字段 ⇒ 跳过校验（旧卡兼容），回执记 `identity_check: skipped_no_model_declared`。
3. **放行判据写死 ≥2/3 有效通过票**：`valid_total` 必须等于注册席位数（缺票不算有效票），`pass_count * 3 >= valid_total * 2` 才放行。
4. **票落账本**：每票写 `ledger.json` 的 `review_votes`，含 `reviewer_id`/`verdict`/`valid`/`reason`/`provider`/`model`/`selfreported_model`/`at`。

**四个 `blocked_reason` 各不相同**（同一句原因盖住四种情形＝分支没写全）：`review_quorum_not_reached`（缺票）／`review_tie`（平票）／`review_identity_mismatch`（同源）／`review_model_mismatch`（自报不符）。selftest 有一条专门断言这四个值互不相同。

**文档同步**：SKILL.md 两处「并行时 cost 一律传 0，成本闸等于开着」的旧口径已标为修正（177 行、465 行）；字段速查表补 `reviewer_models`／`sailor_model`／`require_model_selfreport`；坑清单加第 4 条（clean 脏保护）。


## 1.9.2 — 2026-11-24（口径与交付面批）

文档面批：修正本件的能力措辞、明确定位，并记录交付面脚本。⛔ 本条只记文档面；代码侧改动由同批其他工作流完成。

**1. D4 文档口径修正：清掉「隔离」类措辞，加能力边界声明。**

此前 SKILL.md 与 README 多处写「worktree 隔离」，暗示本件具备文件系统隔离能力——它没有：worktree 白名单只是约定层约束，只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本轮：

- 清掉所有描述本件能力的「隔离」类措辞：SKILL.md 的自检覆盖清单、「放宽档」与「DX 档」两处「没动的」清单、README 的「舱界隔离」与「隔离与确定性」、README.en 的「isolated worktrees」等，均改为「约束／约定」类中性表述；
- SKILL.md 新增**能力边界声明**：worktree 白名单是约定层约束，不是 OS 级沙箱；本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱；
- 串行席的「盲」是诚实缺口条目：保留原意，措辞改为「本件只做到不把前席 verdict 拼进后席的 env／文件」，不再用「环境隔离」这一说法。

**2. 新增「立意边界」一节。**

SKILL.md 在「成本与不可逆动作」之后新增「立意边界」：天明渡Aurora 是受控工程任务的可恢复长程执行工位，不是自主编码代理；执行可无人值守，放行须有可审计的多方判据——默认不合并、默认不推送、不自行扩大权限或预算；预算、尝试数、票数三项任一越线即停在原地等人，而不是自行降级绕过。

**3. 新增交付面脚本（此处记录，实现属同批代码侧工作流）。**

- `scripts/pack.py`：交付打包，剔除 `.快照型/`、`__pycache__/`、`*.pyc`、`.DS_Store`；
- `scripts/check_delivery.py`：体量／交付面／引用／P7／禁用词五件闸。

**4. 代码侧改动（同批，其他工作流完成）。**

D1 预算硬停、D2 尝试数跨进程持久、D3 clean 脏保护、D5 多票身份校验，均由同批代码侧改动完成；本条不展开实现细节。

自检用例数此处不写死（代码侧仍在改动），见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出。

## 1.9.1 — 2026-11-24（文档可读性批）

只改文档，⛔ 不动代码逻辑。两条都是「第一次读的人会卡在哪」。

**1. 状态流转补图。** 原来只有四行箭头，看不出 L0 自迭代是个循环、看不出卡在哪一环会停在
`stuck`。现在有一张完整的 ASCII 图：`pending → planning →` 预检不过直接 `stuck`；L0 循环框
里画出「第 1 轮 implement／第 2 轮起 fix → build → test 硬门 → review → goal_check → 本轮
全绿？」以及「否 → 还有轮次？」的两条出路；`stuck` 的三个续跑入口（验收标准改过自动重来／
`--rework` 强制重来／人给了答复注入 `$AURORA_REPLY`）也画进去了。L1 分歧闸单独一段说明：
它是旁路诊断，有检测权没有通过权。

**2. 字段收拢成速查表。** 原来 `approval_policy`、`model_group`、`fix_command`、
`panel_commands`、`flip_threshold`、`panel_budget`、`goal`／`goal_check`、`feedback_command`
散成六七段密集文字，夹在 JSON 示例后面。现在收成三张表：必填／执行命令／可选调参，每个字段
一行「默认值 + 作用」。原来那些段落里的信息一条没丢，只是重新组织了。

**3. 开篇加三句话心智模型。** 一上来就是箭头链，读者不知道「卡」是什么、「stuck」意味着什么。
现在先给三句：一张卡＝一件活／干在临时 worktree 里不碰你的工作区／没跑通停在 `stuck` 但代码
不丢。然后才是箭头链，并指向状态图和字段速查。

**4. JSON 示例精简。** 原来 18 个字段全塞在示例里，读者分不清哪些必填。现在只留八条必填 +
四条核心命令，跑得起来；可选字段指向速查表。

**顺手发现一个真坑并写进文档**：`allowed_paths` 指向的目录必须在仓库里真实存在。git 不跟踪
空目录，worktree 里就不会有它，实现器往里写直接失败（`step=1`，`blocking=tests_fail`）。
这是写文档一致性自检时实测撞出来的——我第一版自检就栽在这。

自检 87 → 91 例，新增四条守住文档：SKILL.md 里有最小卡示例、示例带全部必填字段、示例真能
跑到 `ready_to_commit`、状态图里提到的状态名在代码里都存在。后两条是防「文档与代码脱节」——
以后改字段忘了同步文档，自检会红。

正本与镜像同步。

## 1.9.0 — 2026-11-24（借鉴批）

前两批修「撞不撞墙」和「敲得累不累」，这一批修**花钱和看不见**。三条都从同类工具
（Temporal／Dagster 的阶段续跑、Aider 的 diff、结构化日志）借来，⛔ 不动裁决。

**1. 按阶段续跑：续跑不再重复付实现费。**
以前 resume 一律 `attempts` 归零 → `attempt=1` → 无条件重跑实现器。哪怕代码早写好了、
测试也过了、只是评审挂了，续跑还是把模型再烧一遍。半夜评审挂一次，早上 `--resume`
又付一遍实现费。

现在 `can_skip_implement()` 判四个条件，全满足才跳，⛔ 少一条就老实重跑：
1. 上一轮实现器成功（`step == 0`）——否则代码可能是半成品。
2. 上一轮 build 和 test 都过（`build == 0 and test == 0`）——证明这份代码是好的。
3. 上一轮卡在评审或目标，不是卡在测试——测试红说明代码有问题，得让实现器修。
4. worktree 指纹与上一轮一致——人可能手工改过文件，改过就不认旧结论。

**只跳实现器，不跳 build/test**：实现器是模型调用，一次几毛到几块；build/test 是
shell 命令，几秒。所以「重跑 build/test 复核」几乎免费，「重跑实现器」是真花钱。
跳过的这一轮回执记 `implementation.skipped = true`，⛔ 不悄悄跳；日志明说原因。

配套：stuck 回执补 `fingerprint`（以前只有成功路径写，停卡路径没有，续跑时无从对账）。

**2. `diff` 子命令：commit 前看得见改动。**
以前得自己 `cd .aurora/worktrees/<id>` 再 `git diff`——而 `commit_task` 里明明已经算过
`changed_paths` 和 `worktree_fingerprint`，数据都在手上，就是没给入口。
现在 `diff --task <id>` 给每个文件的增删行数，`--patch` 给完整 diff，`--json` 给机器可读。
新增文件（untracked）单独列，因为 `git diff` 看不到它们。⛔ 只读，不动 worktree。

**3. 结构化日志：`loop.jsonl` 与 `loop.log` 双写。**
以前 `log()` 只写「时间戳 中文消息」，「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」
只能靠 grep 中文。Aurora 的卖点是可核验，日志却是最不可核验的部分。

现在双写：`loop.log` **格式一字未变**（人半夜起来第一眼该看到中文），同时往
`loop.jsonl` 追加一条 JSON。关键事件带结构化字段：`attempt` 事件有 `elapsed`
（step/build/test 各阶段秒数）、`ok`、`skipped_implement`；`stop` 事件有 `blocking_stage`；
`result` 事件有 `state` 和 `fingerprint`。⛔ 21 个老调用点一行都没改——`log()` 的
`**fields` 是可选参数。

自检 77 → 87 例，新增十条：首轮跑一次实现器并卡在评审、resume 跳过实现器、
回执记 skipped、worktree 被改过就不跳（反例）、diff 列改动、diff --patch 出真 patch、
diff 打错 id 给出路、jsonl 每行合法 JSON、attempt 事件带耗时、loop.log 人读格式没被带跑。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.8 — 2026-11-24（Mac/Linux 体验批）

上一批修「第一次用会不会撞墙」，这一批修「在 Mac/Linux 上敲起来累不累」。
四条都是实测出来的日常摩擦，⛔ 不动裁决。

**1. 每次都得敲一长串路径。** `python3 <技能目录>/scripts/aurora.py --repo . status`
——手打一次就想放弃。新增 `scripts/aurora` 转发脚本 + `scripts/install-cli.sh`，
链到 `~/.local/bin/aurora`（不需要 sudo，XDG 标准位置）。之后就是 `aurora status`。
转发脚本只做 `exec python3 scripts/aurora.py "$@"`，⛔ 不复制逻辑，改脚本立刻生效；
`--uninstall` 移除，`AURORA_BIN_DIR`／`AURORA_SKILL_DIR` 可覆盖。
装完会打印该往 `.zshrc`／`.bashrc` 加哪一行，⛔ 不擅自改你的 shell 配置。

**2. 没有 `--version`。** 人没法确认自己装的是哪版、是不是改过的那份。现在 `aurora --version`。

**3. `status` 必须给 `--task`。** 想知道「我这儿有几张卡、各跑到哪了」得先 `ls` 目录再一张张查。
现在不给 `--task` 就列全部，一行一张，stuck 的带上停因与卡在哪一环。

**4. 入口脚本没有可执行位。** `scripts/aurora.py` 是 `-rw-r--r--`，`./aurora.py` 跑不了。
`install-cli.sh` 会 `chmod +x`，自检里也断言了入口脚本可执行。

自检 73 → 77 例，新增四条：`--version`、`status` 列表、入口脚本存在且可执行、入口脚本真能转发参数与退出码。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.7 — 2026-11-24（DX 批）

修上手体验：上一批解决「能不能跑完」，这一批解决「第一次用会不会撞墙」。
七条全是对着实测出来的新手坑改的，⛔ 不动任何裁决逻辑。

**1. 示例卡以前是坏的。** `tasks.example.json` 里 `implement_command`／`build_command`／
`test_command` 全是 `null`，照抄的人第一次跑就被预检拒（`adapter_missing,
acceptance_commands_missing`）。新手的第一个动作就是抄示例，结果第一次就被拒。
现在换成能直接跑到 `ready_to_commit` 的演示卡，卡里写明「这是演示，换成你自己的」。

**2. `fcntl` 硬依赖，Windows 上连 `--help` 都跑不出来。** `aurora.py` 与 `selftest.py` 都裸
`import fcntl`，CI 矩阵只能把 Windows 排除在外——把已知缺口写进 CI 而不是修掉。
新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，
零第三方依赖。语义差异在文件头写清了（Windows 锁字节区间、同进程不可重入），
本件「一进程一把锁」的用法不依赖可重入。

**3. `status` 以前吐原始 JSON。** 就是把 `task.json` 原样 dump，几十行字段，人想知道的三件事
一件都没回答。现在默认输出人读摘要：跑到哪了、卡在哪一环、下一步敲什么命令。
`--json` 才吐原始记录。

**4. 没有 `--json`，没法进 CI。** 全仓零命中，退出码只有 0/2/3。现在：
- 全局 `--json` 与子命令 `--json` 都认（写前写后都行，argparse 同名 dest 覆盖问题已修）
- 退出码细分：`4` 预检拒／`5` 重试用尽／`6` 越界／`7` 并发冲突／`8` 状态门拒／
  `9` 验收标准变更（保留 `2` 通用失败、`3` 需人工签字）

**5. 报错不给出路。** 以前 `task not found` 就四个字。现在新增 `AuroraError`，错误自带 `fix`：
打错 id 会列出卡集里现有的 id；没 `init` 会指向 `init`；状态门会按当前状态给出对应命令。

**6. `--resume`／`--rework` 组合反直觉。** 以前标准改过就拒跑，要人再补一个 `--rework`。
但「标准改了」机器自己看得见，没理由让人记住两个开关的组合。现在 `--resume` 自己判断：
标准变了自动按新标准重来并在日志里说明；`--rework` 降级为「标准没变但我想强制重来」。
`--rework` 单独给也当 resume 处理。

**7. `setup.py` 20 个参数平铺。** 航海隐喻（`--sailor`／`--captain`／`--mate`）和真名
（`--implement`／`--reviewer-a`）混在一起。现在分三组：常用／进阶／三个角色，
`--implement` 等真名做主名、航海名做别名，epilog 给「最小可用」一行命令和概念分层说明。
顺手修掉两处写死的「离线 50 例」（实际早已 64 例）。

自检 64 → 73 例，新增九条全部对着上面这些坑。正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、
`pending` 状态门、commit 必须交互终端、无 push/merge/部署入口、指纹对账。
实现器非零退出仍判红。

## 1.8.6 — 2026-11-23（晚）

放宽判断体验：让「挂机过夜跑个小活」真能跑完，而不可逆边界一点不动。

**根因**：`escalation` 从未进 `ready` 合取，所以「`split` 让夜间报废」是文档口径错误。真正的夜间杀手是
**评审与 `goal_check` 只在尝试循环之外跑一次**——build/test 一过就跳出循环，评审挂一次直接 `stuck`，
`max_attempts` 一次都没用上。等于「稍有不顺就报废」，正是「重装装甲车买菜」的体感来源。

- **评审与目标进循环**：每轮跑完 build＋test，过了才跑评审与 `goal_check`（测试就红时评审没意义，先省钱），
  再判这轮是否全绿；不全绿且还有次数就进下一轮跑 `fix_command`。`attempts[]` 每轮多记 `review`／`goal`。
  ⛔ 没松：`step` 非零退出仍判这轮红，实现器挂了不算过。
- **停卡也出诊断**：分歧闸抽成 `evaluate_escalation`，`attempts_exhausted` 那条早退路径也会跑一次，
  `evidence/escalation.json` 一定落盘；回执新增 `blocking_stage`（`tests_fail`／`reviews_vote`／
  `acceptance_vote`／`goal`／`violations`），人一眼看出是卡在哪一环。
- **`goal` 缺 `goal_check` 不再拒整卡**：从预检阻断降为警告，按 `ignored_no_check` 处理（goal 本来就不进裁决）。
  ⛔ 不补判通过。
- **`approval_policy: "none"`**：显式豁免独立评审，退化为单模型连续尝试。回执记 `review_waived: true`；
  卡上若仍写了 `review_commands` 记 `reviews_ignored` 警告且不执行。commit 仍要人工签字。
- **resume 补验收标准对账**（补 1.8.5 遗留缺口）：新增 `acceptance_fingerprint`（acceptance＋goal＋goal_check
  的 sha256 前缀），落 `receipt.acceptance_fingerprint`。`run --resume` 发现标准被改过就拒跑并提示；
  新增 `--rework` 明确丢弃旧 worktree 与分支、按新标准从头实现。这一条是**收紧**，不是放宽。
- 自检 60 → 64 例（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收变更拒跑／`--rework` 重来）。
- 文档：SKILL.md 新增「放宽档」对照表，并修正「`split` 夜间报废」这条错误口径。

## 1.8.5 — 2026-11-23

外部素材（一次公开视频，Always-On AI Agent 的系统设计）落地两条判据，顺带修掉自检里的几个真 bug：

- **拒绝要给修法**：`preflight_refusals` 的每条阻断项都带 `fix` 字段（该补哪个字段、怎么补），`receipt.refusals[]` 与 `result.md` 逐条打印 `- fix：…`。「不合格」不再是终点，拒绝本身就是一张待办。
  另修：`save_task` 落 evidence 时，enrich 判定要求 `payload.state == "stuck"`，而 evidence 摘要自身不带 state，于是 `resume_kind`／`waiting_on` 从来没落进 `task.json`。现在由调用方把这张卡的状态传进去。
- **停因分级＋人的答复有位置**：新增 `STUCK_META`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）与 `waiting_on` 一句话。新增 `reply` 子命令：答复落 `.aurora/tasks/<id>/reply.json`（`from`／`text`／`at`），⛔ 不写 `tasks.json`；`run --resume` 读到即注入 `$AURORA_REPLY`，`loop.log` 记明「等到了谁／裸续跑」。停在「等外部」和「做不下去」从此可分辨，续跑也不必拿同一份旧卡再跑一遍。
- **评审席预算没生效**：`panel_budget` 里 `started = time.time()` 与 `elapsed = time.monotonic() - started` 相减，得出一个巨大的负剩余时间，预算永远用不完。改为一律 `time.monotonic()`。
- **计量器越界改裁决字段**：`aurora_meter.py` 原先连 `receipt.cost_source` 一起改写成 `gateway-log`。那个字段说的是「裁决用成本从哪来」，观测来源改放 `meter.json.cost_source`，回执侧只加 `cost_observed`。
- **自检修三处假失败**：投票命令把 JSON 的双引号塞进 shell 双引号里，命令行在第一个 `"` 处被截断、票全变 unknown（改成只含单引号的 `json.dumps({...})`）；超时用例未 quote `sys.executable`，应用到带空格的 python 路径时整条命令变 exit 127；setup 的 `--implement` 与 `--sailor, --implement` 重复注册（`argparse` 直接抛错，整段用例链断掉）。
- 文档口径：草卡名统一为 `.aurora/first-sail.json`（SKILL.md 与 `setup.py` 的 help 曾写 `first-run.json`，与 README／安装说明／实际落盘不一致）。
- 自检 50 → 60 例（预检 fix／attempts 耗尽分级／答复落盘与注入／resume 记录答复来源）。

## 1.8.4 — 2026-11-23

外部代码审查（GitHub Copilot CLI 只读模式，0 高／6 中／2 低），逐条抽验后修 5 条、改 2 处文档口径：

- **提交闸补指纹对账**：`commit_task` 以前只重查路径，`ready_to_commit` 之后 worktree 再被改，照样提交没验收过的内容。现在与 `receipt.fingerprint` 比对，不等即拒（`content_changed_after_review`），要求先 `run --resume` 重验。1.7.0 装了指纹却只在记录侧用，等于装了锁没上闩。
- **`--task` 走 id 校验**：`task_dir()` 拒空值、`/`、`\\`、`..`。此前 `status`／`clean` 直接把参数拼进路径，可读到存储目录外的 `task.json`，再照它删 worktree 与分支。
- **被忽略路径进复核**：`changed_paths` 走 `ls-files --exclude-standard`，看不见 `.gitignore` 的未跟踪文件；新增 `ignored_paths()`，提交前把落在白名单外的被忽略文件拦住（`ignored_path_outside_allowlist`），只拦不提交。
- **超时输出解码**：`text=True` 下 `TimeoutExpired.stdout` 仍是 `bytes`（已在本机复现），直接进 receipt 会让 `json.dumps` 抛 TypeError，航次收不了尾。改为统一解码后截取。
- **数值字段类型校验**：`max_attempts`／`timeout_seconds`／`cost_ceiling` 给成字符串时原本在比较处抛 TypeError、主入口吐 traceback。现在在校验段直接点名。
- **`clean` 的 `branch -D` 看返回码**：删不掉不再打印 `worktree cleaned`。
- 文档口径：`resource_group` 的串行**只在同一个并行器进程内**成立（两个并行器同开各持一把锁）；安装说明补平台限制（`fcntl` 使 Windows 直接失败）。
- 自检 48 → 50 例（路径穿越被拒、改动发生在验收后 commit 被拒）。

## 1.8.2 — 2026-11-23

首读盲判（`blindread.js` ⭢ 两席外部模型无上下文作答，不同家族）：

- 第 1 席（云端模型）：指到「角色称谓换喻密集」这一具体形状 ⭢ 删 `甲批`／`丙批` 内部代号，首句改成「约束来自卡上的验收命令与人工 commit 门」，说清受谁控制。
- 第 2 席（gpt-6.1-sol）：指到「三种可计算的分歧没列举」（读不懂）与「没有它之前不要对外说」这半句（内部口径漏进 README）⭢ 三种触发逐条列名，删那半句。
- 第 3 席（gpt-6-sol，改后版）：指到「允许路径和保护路径」无主语、「恒 0 的船长让整道闸变装饰」比喻搭不上、「独立测试与审查」是抽象名词清单 ⭢ 三处改成有施事的句子。
- 按复判规矩只判改动段，⛔ 不全文重跑（那是给评审喂疲劳）。

## 1.8.1 — 2026-11-23

- **非交互不再产半张卡**：`--yes`／非 TTY 下必填题没有默认可给，原先落成一句 `ValueError("角色没填全")`。现在直接点名缺 `--sailor`／`--captain` 并给出完整命令行，一张卡都不写。
- **草卡缺口当场点名**（`stub_gaps()`）：build/test/acceptance 仍是 TODO 时逐条列出「还缺几格，直接 init 会被前置预检拒」，⛔ 不猜命令该怎么写。
- **问话开头打印四件事**：命令而非模型名／只有船长有通过权／水手两条命令／全都能跳过。原先实现只打了一句，与 `references/首航问话.md` §一的四句话不一致。
- 文档补 `首航问话.md` 的**失效边界**（单人船／边际成本被喻体抹平／问不到承重格）与角色映射的成立理由（头衔的权威等级＝是否参与 `ready` 与运算），并给出「填完船长当场验一次船」的判据。
- 自检 46 → 48 例（草卡缺口点名、非交互点名缺参数）。

## 1.8.0 — 2026-11-23

- **首航问话**：`setup.py --interview` 按「水手／船长／大副／二副」四题把角色翻成卡字段（`card_from_roles` 纯函数，可单测），四题都能跳过、`--yes` 不提问。
- **硬边界写进代码**：只有船长进 `review_commands`（有通过权）；大副二副只进 `panel_commands`（分歧闸触发才开、只检测不裁决）。缺船长直接 `ValueError`——不给「三席全过」这种更慢更贵的默认。
- 产出草卡 `.aurora/first-sail.json`（`build/test/acceptance` 留 TODO，⛔ 不直接污染 `tasks.json`），并打印 `init --file` 的下一步。
- 新增 `references/首航问话.md`：五题脚本（含可选的「靠岸验货」`goal`＋`goal_check`）、角色→字段表、⛔ 别问清单（不问凭据、不问模型选择、不问 max_attempts）。
- 自检 43 → 46 例（角色映射、缺船长拒、草卡不污染卡集）。

## 1.7.0 — 2026-11-23

甲／乙／丙三批（外部评审 `_rev1123-cost` 挑单后全批）：

- **甲 前置预检**：`preflight_refusals` 在**建 worktree 与跑实现器之前**拒掉确定性「永远不可能 ready」的卡——缺 `implement`/`build`/`test`、`review_commands` 为空（`reviews_pass` 恒 False）、`goal` 无 `goal_check`；写 `reason: preflight_refused` 与 `refusals[]`。`max_attempts>1` 但无 `fix_command` 只警告。`dry-run` 同步打印。
- **乙 评审席串行＋盲评**：一次只开一席，`split` 立即停、两席一致即停、两席互斥即停；后席只拿 `AURORA_PANEL_SEAT`，⛔ 不拿前席 verdict。新增可选 `panel_budget`（整组秒数），超了 `panel_stop: budget_exhausted`；单席或唯一 unknown ⇒ `verdict: panel_incomplete`（⛔ 不当合议、⛔ 不当 settled）。
- **丙 执行账本＋被测指纹**：每条外部命令追加 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint`＝worktree diff＋未跟踪内容的 sha256 前缀（⛔ 不是 commit hash），`result.md` 增 Fingerprint 行。账本不参与裁决。
- 自检 36 → 43 例（预检两例、串行一致/单席/预算、账本、指纹；`panelsplit` 改为「首席即 split ⇒ 停 1 席」，`goalmissing` 改为「预检即拒」）。
- SKILL 硬规则 18 → 21 条，任务卡字段补 `panel_budget`；诚实缺口补三条（缓存未实现／盲评靠环境隔离／指纹 512 KB 边界）。

## 1.6.0 — 2026-11-23

乙批前置（L0 卡内自迭代 + L1 分歧闸 + resume）：

- **L0 真循环**：`max_attempts` 此前全文只在 `validate_task` 出现、`run_task` 零引用——等于没有重试。现在第 1 次跑 `implement_command`，第 2 次起跑 `fix_command`（无 `fix_command` 则只试一次），每轮重跑 build＋test，逐轮记 `attempts[]`，日志打 `attempt n/m`；耗尽写 `reason: attempts_exhausted` 后 `stuck`。
- **新增可选卡字段**：`fix_command`、`panel_commands`（**≤3 席，超了校验直接拒**，成本护栏）、`flip_threshold`（≥1，默认 2）。
- **L1 分歧闸**（放在 feedback 段之前，三个 trigger 全是可计算量）：`flaky_evidence`（同一证据翻转，有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」当升级理由。
- **评审席只检测、不裁决**：各席输出 `verdict: pass|fail|split`，多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`；`panel` 永不写 `state`、不进 `ready` 合取——`split` 仍停在 `stuck`。无 `panel_commands` 时记 `no_panel`。
- **`run --resume`**：修掉「`init` 重跑丢 `worktree` 字段 ⇒ `worktree already exists`」的坏路径（实测 `run1 stuck → init → run2 exit 2`）。`resume` 复用原 worktree 与已写代码，是 `stuck` 的唯一正确续跑入口。1.2.0 里「重跑须人工 `init` 重置」一句作废。
- `receipt` 增 `attempts`／`escalation`；`result.md` 增 `Attempts: n/m`、`Escalation:` 行。
- 自检 31 → 36 例：fix 自愈、attempts 耗尽、resume 不撞 worktree、panel 检出 split 但不放行、无 panel 记 `no_panel`。
- SKILL 硬规则 16 → 18 条（改第 13 条状态门口径），补任务卡新字段说明；诚实缺口加三条（`resume` 不校验旧代码对新验收、flaky 判据粗、评审席不放行的效率损失与 L2 未实现）。

## 1.5.0 — 2026-11-23

- **单入口透传**：`aurora.py setup` / `aurora.py meter` 把参数原样交给子脚本。走 `sys.argv` 手动分发，⛔ 不塞进主讲机解析器（`REMAINDER` 在子命令后遇选项会吞参数，flag 重名会搅乱语义）。
- **opt-in 计量** `scripts/aurora_meter.py`：读网关用量日志（JSONL 或数组），按 `--id-key` 过滤、按 `--cost-key`（含 `usage.cost` 等嵌套名）取成本，写 `evidence/meter.json` + `receipt.cost_observed` + `cost_source=gateway-log`。
- 硬边：不改 `state`／`ready`／`cost`（写前写后做键快照比对，被改动就拒写）；超 `cost_ceiling` 只警告。日志格式不猜——对不上就调 key 或先 `--dry-run`。
- 自检 29 → 31 例：`aurora.py setup` 透传不自行解析参数、meter 回填且不动裁决字段。
- SKILL 硬规则 15 → 16 条；新增「计量（opt-in）」段。

## 1.4.0 — 2026-11-23

- **首次接入向导** `scripts/setup.py`（骨架照文林箧 setup.sh 的 5 段：体检／采集／探测／落地／下一步）：给一张真能跑通的 `hello-aurora` 演示卡、写 `.aurora/FIRST_RUN.md`、打印可直接粘的命令。
- 两条照抄的硬规矩：**取值只走命名参数**（防「按顺序喂答案」在插问时静默错位；`--yes` 不提问、非 TTY 自动等同 `--yes` 并明说）；**先探测再落盘**（`--dry-run` 的闸在真正写文件那层，并打印卡数计数验收）。
- 安全边：重复接入默认拒（exit 3），`--force` 才重写；旧卡集备份为 `tasks.json.bak-<时间戳>`；**保留用户自己加的卡**，只替换同名卡；卡过 `aurora.validate_task` 同一套校验。⛔ 不收凭据、不跑外部实现命令。
- 自检 26 → 29 例：干跑不落盘、落地写卡与说明、重跑拒 + `--force` 保留用户卡。

## 1.3.0 — 2026-11-23

- **并行调度**：新增 `scripts/aurora_parallel.py`（挑 `pending` 卡、`--jobs` 默认 2／上限 4、`--tasks` 指定、`--budget` 上限之和预检、按 `resource_group` 串行同组、逐卡前缀输出、末行汇总）。⛔ 不裁决、不 commit、不写 state。
- **git 串行化**：`worktree add/remove` 与 `branch -D` 包进 `.aurora/git.lock`（`flock` 阻塞），只在 git 那几百毫秒持有；跑命令时不持锁。
- **网关接口位**：所有外部命令收到 `AURORA_TASK_ID`／`AURORA_STAGE`／`AURORA_MODEL_GROUP`；新增可选卡字段 `model_group`（非空字符串校验）。本件只提供名字，不解释、不调用任何网关（magpie 等由命令侧自理）。
- 自检 22 → 26 例：异卡并行各自 worktree、真并发重叠（用起止时间戳判）、同卡第二次 `run_locked`、预算预检 `budget_refused`。
- SKILL 硬规则 14 → 15 条；新增「并行」「外部网关接口」两段；诚实缺口补并行三条（只防同 worktree 不防端口/库冲突、`--budget` 非真实计量、并行时 `--cost` 一律 0 等于成本闸关闭）。

## 1.2.0 — 2026-11-23



- **单写者锁**：`run` 在 `.aurora/tasks/<id>/.lock` 上 `flock` 非阻塞独占；拿不到即退（`run_locked`），⛔ 不改状态。
- **状态门**：只有 `pending` 能进 `run`；`stuck`／`ready_to_commit`／`committed` 一律拒（`state_gate`），重跑须人工 `init` 重置。这两条同时挡住 git hook 递归与重复调度。
- **`feedback_command`（可选）**：review 之后单独跑，产物只落 `evidence/feedback.md`，退出码不计 `ready`、不驱动状态；跑完做二次 diff 扫描，worktree 内任何新写入记 `feedback_side_effect` 并阻断。
- **commit 人机门**：`--yes` 之外还要求交互终端；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。`--yes` 不再是可在 cron 里预置的标志位。
- 自检由 16 例扩到 22 例（新增：非交互 commit 拒、状态门、锁、反馈副作用、反馈非零退出不阻断）。
- SKILL 硬规则扩到 14 条；README／README.en 同步；诚实缺口改写（触发层前置件已齐，可接只调 `run`/`status`/`dry-run` 的触发器）。

## 1.1.0 — 2026-11-23

- 加可选目标层：`goal`（人读终局）＋`goal_check`（外部命令）。`goal_check` 在 review 之后跑，退出码并入 `ready` 合取，退出码与输出摘要写进 `receipt.json`。
- 真值表进硬规则：任一必需证据失败即 `stuck`；PASS 不得补偿 FAIL；声明 `goal` 却无 `goal_check` ＝ `missing_check` ＝ 失败。
- `dry-run` 打目标层缺失/未声明的提示；任务卡六问自检模板与 `judgment_cases` 降级说明写进 SKILL（不新增子命令、不新增顶层判据字段）。
- `alternative_route.md` 限定写任务目录、不进裁决（写进 worktree 会被 `outside_allowlist` 阻断）。
- 自检加 5 例（goal_check 通过／失败／缺失三种走向＋receipt 留证）。
- 改动依据：两席外部独立评审指出「acceptance 从未接线」为本病根；本版只做接线，不做 P2/P3/P4/P5 概念扩充。

## 1.0.0 — 2026-11-22

- Created the independent `天明渡Aurora` skill.
- Added the `aurora-crossing` CLI entrypoint.
- Added isolated worktrees, temporary branches, task states, hard limits, allowlists, and protected paths.
- Added auditable JSON/Markdown receipts.
- Added offline selftests and negative cases.

