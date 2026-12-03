# 卡生命周期：三种状态各能改什么（2026-12-01，aurora-guard-p1）

> **这份文件存在的理由**：2026-12-01 出了两件事，都不是「不知道规矩」，是**规矩没落成闸**。
>
> ① 宿主把**已入港**的 `mutual-learning-operations-p1`（航次 61128VF，commit 63609853）
> 当成未竟卡去改卡面。改完才发现那张卡早就靠岸，改动只能整件回滚——白干一轮。
> ② 同时查出 `mutual-learning-visual-p1` 与它**撞同一个航次码** 61128VF，而 `status`
> 照常显示、没人报错。40 张卡里逐行比对六位码，本来就没人会做。
>
> 两件事的共同点：**错的那一步没有任何东西拦它**。所以本卷不写「请注意」，
> 写的是两条命令和它们的退出码。

## 一、三种状态，三个写面

「入港」＝ 这张卡已经跑过、已经签过字，或者已经作废。判据只有一条：
`task.json` 里的 `state` **不是 `pending`**。

| 状态 | 卡面（`cards/**.md`） | 库内 `task.json` | 想改怎么办 |
|---|---|---|---|
| `pending` | **可改**。改完 `aurora intake --file <卡面> --force` 重收 | 可改（`intake --force`／`init --force` 都只对 pending 生效） | 直接改；改完跑 `aurora cardcheck --path <卡面>` 应是 rc=0 |
| `committed` | **只读**。改卡面无效——库里那份才是真值，卡面已经不被读了 | **只读**（历史码、`evidence`、`commit` 都是账） | 开**同族 supersede 新卡**（见第二节），⛔ 不改旧卡 |
| `cancelled` | **只读**。同上 | **只读** | 同 supersede；或开一张全新的卡，在 `origin` 里写清「替代已作废的 X」 |

「跑过但被重置回 `pending`」的卡（`status` 会标 `已航 N 轮`）按 `pending` 处理，
但改之前先想清楚：它上面有 `evidence`，改卡面不会清掉那些证据，只会让卡定义与证据对不上。

**为什么 committed 卡面只读。** 卡面是**入库时的声明**，`origin.sha256` 就是那一刻的指纹。
卡跑完之后，真值搬到了 `.aurora/tasks/<id>/task.json`（状态、证据、commit、航次码）。
此时再改卡面，改的是一份**已经不被读的副本**——`status`、`brief`、`commit` 全都看库里那份。
改它不会生效，只会让人误以为「改了，它应该按新标准跑」。

同仓的正式 `intake`、`init` 与提交后索引同步共用 `.aurora/tasks-index.lock`。
正式登记在锁内读取现状、保存卡和发布索引。收卡预演不取这把写入锁，`init` 的批量替换和
`--force` 的状态条件沿用原规则。这把锁只协调上述入口对索引的写入。

## 二、supersede：改动怎么落地

committed 卡的改动**一律走新卡**，命名 `<id>-p2`（再改 `-p3`，以此类推）：

```text
mutual-learning-operations-p1        ← 已入港，只读
mutual-learning-operations-p1-p2     ← 新卡，写清「改了什么、为什么改」
```

新卡必须做到三件事：

1. **`id` 用 `<旧 id>-p2`**，同族可 grep（`ls .aurora/tasks | grep '^<旧 id>'`）。
2. **`origin` 里引用旧卡**：`"origin": {"file": "cards/<旧 id>.md", "note": "supersede <旧 id>（航次 <旧码>，commit <sha>）：<改什么>"}`。
3. **`description` 第一句就说「替代 X」**，并写清旧卡哪条不再成立——否则下一个人会以为两张卡都要跑。

⛔ **不要**把旧卡的 `state` 改回 `pending` 来「重跑」。要重跑一张卡用 `run --rework`；
要把卡退回 `pending` 是改真值，得人自己动手并说清理由（`init` 的收卡守卫就是拦这个的）。

## 三、撞号：发现 → 修 → 复扫 → 留痕

航次码（`voyage_code`）是**全库唯一**的六到七位号：`年末位 + 月 + 日 + 小时字母 + 序号字母`
（如 `61201LA`）。它只作显示前缀与 `brief --ref` 的入口，`task_id` 仍是唯一主键——
但两张卡同号时，`brief 61128VF` 会一次列出两张，人分不清在说哪一趟。

### 3.1 发现：`aurora codes`

```bash
python3 scripts/aurora.py codes          # 人读：code／task_id／state 三列 + 冲突标记
python3 scripts/aurora.py codes --json   # 机器读：tasks[] + conflicts + format_errors + ok
```

- 撞号（两张卡同号）或格式异常（不是 `\d{5}[A-Z][A-Z]{1,2}` 形）⇒ **rc=2**。
- 干净 ⇒ rc=0，末行 `⇒ 航次码全库唯一，格式合法（rc=0）`。
- 未 pin 的旧卡会显示「将会分配的号」（`· 未固定`）——那是预测，不是账。

### 3.2 修：`aurora codes --fix`

```bash
python3 scripts/aurora.py codes --fix
```

只动**两类**卡：

- `state == "pending"` **且** `current_run` 为空（没发过船）；
- 且它在一组撞号里不是「留号的那张」（同组里 pending 未发船、建卡最早的那张留号）。

重排时写 `voyage_code_prev` 留痕（旧号不丢），新号在同一小时桶内顺延，⛔ 不跨桶乱跳。

**committed／cancelled／任何跑过的卡：一个字都不动**，并打印
`历史码不改  <code>  <task_id>（state=committed）`。这类撞号只能人工确认后另开工单——
本件不替你判断「哪张才是对的」。

### 3.3 复扫：修完再跑一次 `codes`

`--fix` 自己会在最后复扫一遍并打印结果，但**别只看它那一遍**：修完自己再敲一次
`aurora codes`，确认 rc=0。若仍 rc=2，说明剩下的冲突都在已入港卡上——那是要人判的，
⛔ 不是「再跑一次 --fix 就好了」。

### 3.4 留痕：CHANGELOG 记一行

重排是**改真值**，必须在 `CHANGELOG.md` 记：哪张卡、旧号 → 新号、为什么、`voyage_code_prev` 的值。
本卷对应的那次（`mutual-learning-visual-p1` 61128VF → 61128VI）就记在 CHANGELOG 的
`aurora-guard-p1` 条目里。

## 四、新号是怎么发出来的（`voyage_code()` 的现行口径）

```text
1. 卡上已有 voyage_code  ⇒ 原样返回（用户手给的号是权威，⛔ 不改写）
2. 没有 ⇒ 按 task.json 的建卡时间算前缀：年末位 + 月 + 日 + 小时字母
3. 起点序号 = 同小时兄弟卡按建卡时间排序，本卡排第几位
4. **扫全库已 pin 的码当占用表**；起点号被占了就在同一小时桶内顺延（A→B→…→Z→AA）
5. 找到没被占的号才返回，由 save_task 写进 voyage_code
```

第 4 步是 2026-12-01 补的。补之前只有第 3 步——两次建卡各算一次，都拿到 `VF`。
**第 3 步不可靠**：`save_task` 用 `os.replace` 原子重写 `task.json`，macOS 上这会**刷新
birthtime**，于是老卡在「按建卡时间排序」里排到新卡后面。所以序号只是起点，唯一性由第 4 步保证。

## 五、改卡前的三条（与 SKILL.md 同一份口径）

1. **先查状态**：`aurora cardcheck --path cards/<卡面>.md`。rc=0 才动手；
   rc=3 就是已入港，改卡面无效，走 supersede；rc=4 是卡面本身不成立或库里没这张卡。
2. **再查撞号**：`aurora codes`。rc=2 先修号再谈改卡——否则改完的卡可能又撞一次。
3. **committed 只读**：改动以 `<id>-p2` 形式开新卡并引用旧卡，⛔ 不改旧卡卡面、⛔ 不改旧卡 `state`。

## 七、卡不入库，判据上提（2026-12-01 用户令批）

**卡是消耗品，判据才是正本。** 一张卡的生平（指令、验收、回执、loop.log、evidence）都在
`.aurora/tasks/<id>/`，而 `.aurora/` 自 11-27 起就不入 git——那是可重建的运行现场。卡面文件
再单独进 git，等于只留尸体的脸、不留尸体：**只有指令没有结果，谁也没法从 git 里复核这趟干成了什么**。
所以从 1.34.1 起：

- **`cards/` 不入 git**（`.gitignore` 里排掉）。卡面仍在盘上、仍归 `intake`／`cardcheck` 管，
  也仍在 worktree 里被船员读（worktree 从仓库 checkout，卡面不在库里就不进 worktree；
  船员读的是 `.aurora/tasks/<id>/task.json`，不受影响）。
- **判据必须上提**：卡里新立的边界、口径、禁令（那种以后还会被引用的句子），收航前抄进
  `references/` 对应卷——那里才是判据正本，才进 git、才有演进史。`land` 的「岸上收工」那行
  会捎一句提醒，但机器判不了「哪句是判据」，这一条靠人。
- **没上提的判据等于没落地**：卡被 `.aurora` 清理、被改名、被 supersede 之后，没人能再找到它。
  这正是 `aurora-perf-p1` 那三条禁令、以及「账不带时间戳」这类口径必须进 references 的原因。
- **血缘仍可查**：`source`／`user_intent`／`lineage` 写在卡里，卡留在 `.aurora`；要引用某张卡
  就在 references 里写明卡 id 与航次码，⛔ 不指望 git 里还有那份卡面。

⛔ 本卷不做：不建卡面快照库（与第六节同一条），不把 `.aurora` 纳入版本控制
（279 MB／13 万文件级，见 `.gitignore` 注释），不自动判断「哪句是判据」。

## 六、本卷不做什么

- ⛔ 不建卡面快照库：本件只做「状态非 pending → 拦改」这一层，不比 sha。
  卡面改动与入港时快照的逐字比对需要历史快照，那是另一件事。
- ⛔ 不自动改已入港卡、⛔ 不自动重排历史码。`--fix` 的边界就是 pending 未发船。
- ⛔ 不改状态机、不改 `preflight`／`commit`／`land` 的放行条件。本卷只管「编号」与「入口闸」。
