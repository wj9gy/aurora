#!/usr/bin/env python3
import argparse
import contextlib
import hashlib
import json
import os
import re
import socket
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import tempfile
import time
import uuid
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Optional

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ".aurora"
VERSION = "1.35.3"

# 跨平台文件锁（2026-11-24 加）：同目录模块，直接按路径导入，⛔ 不依赖包结构。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import channels
import crew
import improvement
import review_policy
import runtime_policy
import skillchain
import filelock  # noqa: E402  （必须在 sys.path 调整之后）
import executor as executor_layer  # noqa: E402  （executor 契约层，2026-11-25 落）
STATE_STATES = {
    "pending", "planning", "implementing", "testing", "fixing",
    "reviewing", "stuck", "ready_to_commit", "committed", "cancelled"
}

# 退出码表（2026-11-24 加，DX 批）：以前只有 0/2/3 三个值，脚本想区分「预检拒」和「测试红」
# 只能去 grep 中文日志。现在按停因细分，⛔ 不改任何裁决——码只是把既有结论翻译成机器可读的形式。
#   0  成功（ready_to_commit / committed / 查询类命令正常返回）
#   2  通用失败（旧口径保留，未细分的错误仍走这里）
#   3  需要人工签字（commit 缺 --yes 或非交互终端；autocommit 条件不满足也走这里）
#   4  预检拒（卡本身不成立，还没花钱）
#   5  重试用尽（attempts_exhausted：测试红／评审红／目标未达成）
#   6  越界（violations：改动越过 allowed_paths／protected_paths）
#   7  并发冲突（run_locked：同一张卡已有 run 在跑）
#   8  状态门拒（state_gate：当前状态不允许这个动作）
#   9  验收标准变更（acceptance_changed：resume 时标准被改过，需 --rework）
EXIT_OK = 0
EXIT_FAIL = 2
EXIT_NEEDS_HUMAN = 3
EXIT_PREFLIGHT = 4
EXIT_ATTEMPTS = 5
EXIT_VIOLATIONS = 6
EXIT_LOCKED = 7
EXIT_STATE_GATE = 8
EXIT_ACCEPTANCE_CHANGED = 9
EXIT_CLEAN_DIRTY = 10  # clean 遇到脏 worktree，原样保留（D3）
EXIT_DELIVERY_PARTIAL = 11  # commit 已成功，但尚未接入正本
EXIT_WAIT_TIMEOUT = 4  # `wait` 等到超时仍未到终态（与 EXIT_PREFLIGHT 同值：都是「外部条件没到位」）

# 停因 → 退出码。⛔ 未列出的停因落 EXIT_FAIL，不猜。
REASON_EXIT = {
    "preflight_refused": EXIT_PREFLIGHT,
    "adapter_missing": EXIT_PREFLIGHT,
    "acceptance_commands_missing": EXIT_PREFLIGHT,
    "review_quorum_invalid": EXIT_PREFLIGHT,
    "reviews_never_pass": EXIT_PREFLIGHT,
    "attempts_exhausted": EXIT_ATTEMPTS,
    "violations": EXIT_VIOLATIONS,
    "tests_fail": EXIT_ATTEMPTS,
    "acceptance_vote": EXIT_ATTEMPTS,
    "reviews_vote": EXIT_ATTEMPTS,
    "goal": EXIT_ATTEMPTS,
    "cost_ceiling": EXIT_FAIL,
    "delivery_partial": EXIT_DELIVERY_PARTIAL,
}


class AuroraError(Exception):
    """带出路的错误（2026-11-24 加，DX 批）。

    以前报错是光秃秃一句「task not found」——人知道错了，但不知道该敲什么。
    现在错误自带 `fix`：⛔ 不是安慰话，是一条能直接照抄的命令或动作。
    """

    def __init__(self, message, fix=None, code=None):
        super().__init__(message)
        self.message = message
        self.fix = fix
        self.code = code

    def render(self):
        text = self.message
        if self.fix:
            text += f"\n  fix：{self.fix}"
        return text


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(prefix=".%s." % path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_git(repo, *args, timeout=30, text=True):
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        timeout=timeout,
    )


def log(task_dir, message, **fields):
    """写一行日志（2026-11-24 加结构化；2026-11-25 加实时回显）。

    **双写，不是替换**：`loop.log` 保持人读（时间戳 + 中文消息，grep 友好、肉眼可读），
    同时往 `loop.jsonl` 追加一条 JSON。⛔ 不改 loop.log 的格式——已有用例在 grep 它，
    而且人半夜起来看日志，第一眼该看到的是中文，不是 JSON。

    为什么要 jsonl：Aurora 整个卖点是「可核验、留证据」，但日志一直是全仓最不可核验的部分。
    「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」只能靠 grep 中文。有了 jsonl，
    回执里的结论和日志里的过程能对账，也能直接喂给脚本算耗时。

    **为什么还要回显**（2026-11-25 用户提）：`run` 一张卡要跑几分钟到几十分钟，
    以前全程静默——只有跑完才吐一行摘要。人坐在那儿不知道它在干什么、是不是卡死了、
    卡在哪一步。日志写进文件不等于「看得见」。现在每行同时打到 stderr（`flush=True`），
    终端里就是一条滚动的航海日志。

    ⛔ 打到 stderr 而不是 stdout：`--json` 的 stdout 要留给机器读的 JSON，
    混进日志就解析不了。stderr 是日志该去的地方，`2>/dev/null` 也能一键关掉。

    `fields` 是可选的结构化补充（stage／ok／dur 之类）。⛔ 不传就只记 message，
    所以 21 个老调用点一行都不用改。
    """
    stamp = utc_now()
    line = f"{stamp} {message}"
    with open(task_dir / "loop.log", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    record = {"ts": stamp, "msg": message}
    if fields:
        record.update(fields)
    try:
        with open(task_dir / "loop.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 日志写不进去不该让整张卡报废
    if _ECHO["on"]:
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # 终端没了（管道被关）也不该让卡报废
        # 1.26.0（豆包等 GUI harness）：那些 harness 只把 stdout 当回执，stderr 直接吞掉，
        # 于是「日志在打、会话里看不见」。开了镜像后同一行也进 stdout，肉眼能读。
        # ⛔ 只在 --json 之外开（JSON 分支的 stdout 必须干净），由 main() 统一裁决。
        if _ECHO["stdout"]:
            try:
                print(line, flush=True)
            except (OSError, ValueError):
                pass


# 实时回显开关。默认关，由 main() 按 --json / --quiet 打开。
# ⛔ 用可变容器而不是 global 语句：模块级 bool 在函数里赋值要 global，容易漏。
_ECHO = {"on": False, "stdout": False}


def set_echo(on: bool, mirror_stdout: bool = False) -> None:
    """打开／关闭日志实时回显（打到 stderr）。

    `mirror_stdout` 为真时同一行再往 stdout 打一份——给「只认 stdout 的 harness」用
    （豆包 GUI 会话、某些 IDE 的 exec 面板都把 stderr 丢掉了）。default 关，
    以免污染 `2>/dev/null` 这类既有用法。
    """
    _ECHO["on"] = bool(on)
    _ECHO["stdout"] = bool(on) and bool(mirror_stdout)


def validate_task(task):
    required = [
        "id", "description", "acceptance", "allowed_paths", "protected_paths",
        "max_attempts", "timeout_seconds", "cost_ceiling"
    ]
    missing = [key for key in required if key not in task]
    if missing:
        raise ValueError("missing task fields: " + ", ".join(missing))
    for key in ("max_attempts", "timeout_seconds", "cost_ceiling"):
        if isinstance(task[key], bool) or not isinstance(task[key], (int, float)):
            raise ValueError(f"{key} must be a number, got {type(task[key]).__name__}")
    if not task["id"] or "/" in task["id"] or "\\" in task["id"]:
        raise ValueError("invalid task id")
    if not isinstance(task["acceptance"], list) or not task["acceptance"]:
        raise ValueError("acceptance must be a non-empty list")
    if task["max_attempts"] < 1 or task["timeout_seconds"] < 1 or task["cost_ceiling"] < 0:
        raise ValueError("invalid limit value")
    if "total_timeout_seconds" in task:
        if (isinstance(task["total_timeout_seconds"], bool)
                or not isinstance(task["total_timeout_seconds"], (int, float))
                or task["total_timeout_seconds"] < 1):
            raise ValueError("total_timeout_seconds must be a positive number")
    # 评审席单独预算（2026-11-25 加）：评审要读被改的文件、跑闸门、再逐条判，
    # 比实现器慢得多。实测（geo-parity-p0）：实现 102 s，评审 300 s 被杀。
    # ⛔ 不能因为评审慢就判它「不通过」——那是把「没跑完」读成「不合格」。
    if "review_timeout_seconds" in task:
        if (isinstance(task["review_timeout_seconds"], bool)
                or not isinstance(task["review_timeout_seconds"], (int, float))
                or task["review_timeout_seconds"] < 1):
            raise ValueError("review_timeout_seconds must be a positive number")
    if task.get("approval_policy", "legacy_all") not in {"legacy_all", "majority", "none"}:
        raise ValueError("approval_policy must be legacy_all, majority or none")
    # 技能连锁（1.30.11）：卡上 `skills` 是**建议位**，只递位置，⛔ 不进 ready 合取。
    # 形状错了当场拒：这条清单会被拼成环境变量递给实现器，糊出来的东西它读不懂。
    if "skills" in task:
        chain = task["skills"]
        if not isinstance(chain, list):
            raise ValueError("skills must be a list")
        for idx, item in enumerate(chain, 1):
            if not isinstance(item, dict):
                raise ValueError("skills[{}] must be an object".format(idx))
            for key in ("name", "path"):
                if not isinstance(item.get(key), str) or not item[key].strip():
                    raise ValueError("skills[{}].{} must be a non-empty string".format(idx, key))
            if item.get("relation") not in (None, "applies", "touches"):
                raise ValueError("skills[{}].relation must be applies or touches".format(idx))
    # 航道资源画像（1.30.55）：只校验形状与正数；默认值在 aurora_capacity 统一给。
    resources = task.get("resources")
    if resources is not None:
        if not isinstance(resources, dict):
            raise ValueError("resources must be an object")
        unknown = set(resources) - {"lanes", "memory_mb", "disk_mb", "exclusive"}
        if unknown:
            raise ValueError("resources has unknown fields: " + ", ".join(sorted(unknown)))
        for key in ("lanes", "memory_mb", "disk_mb"):
            value = resources.get(key)
            if value is not None and (isinstance(value, bool)
                                      or not isinstance(value, (int, float)) or value <= 0):
                raise ValueError(f"resources.{key} must be a positive number")
        if resources.get("lanes") is not None and int(resources["lanes"]) != resources["lanes"]:
            raise ValueError("resources.lanes must be an integer")
        if "exclusive" in resources and not isinstance(resources["exclusive"], bool):
            raise ValueError("resources.exclusive must be a boolean")
    if "exclusive" in task and not isinstance(task["exclusive"], bool):
        raise ValueError("exclusive must be a boolean")
    # 卡级船员（1.30.9）：为单个航次单独指定船长／大副，⛔ 不动全局 crew.json。
    if "crew" in task:
        crew.validate_card_crew(task["crew"], where="crew")
    # 卡上声明的「没验的」（1.30.6）：人／实现器自己说清哪条边界没验。
    # ⛔ 只收字符串数组，⛔ 不拿来改判——它只让「没验」从沉默变成一行字。
    known_gaps = task.get("known_gaps")
    if known_gaps is not None:
        if not isinstance(known_gaps, list) or any(
                not isinstance(item, str) or not item.strip() for item in known_gaps):
            raise ValueError("known_gaps must be a list of non-empty strings")
    # 反向用例（falsifier，2026-11-29 教师令「加个简单约束」）：写卡人自答
    # 「什么情况这张卡应判失败」。只校验形状（非空字符串数组），⛔ 不进 ready 合取、
    # ⛔ 不改判据、⛔ 不让模型裁决——和 known_gaps 同为显示层自述，价值在逼写卡人把
    # 隐性假设显性化。旧卡无此字段照常兼容。
    falsifier = task.get("falsifier")
    if falsifier is not None:
        if not isinstance(falsifier, list) or any(
                not isinstance(item, str) or not item.strip() for item in falsifier):
            raise ValueError("falsifier must be a list of non-empty strings")
    # 任务来源／用户元指令／拆并血缘（1.32.x 教师令 2026-11-30）：
    # 写卡可以朦胧，但「这活哪来的」不能丢。三件都是**显示层自述**，⛔ 不进 ready 合取、
    # ⛔ 不进裁决；形状错了当场拒（它们会被回执与 GUI 直接读，糊出来的读不懂）。
    task_source = task.get("source")
    if task_source is not None:
        if isinstance(task_source, dict):
            unknown = set(task_source) - {"kind", "ref", "note"}
            if unknown:
                raise ValueError("source has unknown fields: " + ", ".join(sorted(unknown)))
            if any(not isinstance(task_source.get(k), str) or not task_source.get(k).strip()
                   for k in ("kind", "ref") if task_source.get(k) is not None):
                raise ValueError("source.kind / source.ref must be non-empty strings")
            if not (task_source.get("kind") or task_source.get("ref") or task_source.get("note")):
                raise ValueError("source must say where the card came from")
        elif not isinstance(task_source, str) or not task_source.strip():
            raise ValueError("source must be a non-empty string or {kind, ref, note}")
    user_intent = task.get("user_intent")
    if user_intent is not None and (not isinstance(user_intent, str) or not user_intent.strip()):
        raise ValueError("user_intent must be a non-empty string (用户原话)")
    lineage = task.get("lineage")
    if lineage is not None:
        if not isinstance(lineage, dict):
            raise ValueError("lineage must be an object")
        unknown = set(lineage) - {"split_from", "split_into", "note"}
        if unknown:
            raise ValueError("lineage has unknown fields: " + ", ".join(sorted(unknown)))
        for key in ("split_from", "split_into"):
            ids = lineage.get(key)
            if ids is None:
                continue
            if (not isinstance(ids, list) or any(not isinstance(i, str) or not i.strip() for i in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError(f"lineage.{key} must be a list of unique non-empty card ids")
        if lineage.get("note") is not None and not isinstance(lineage["note"], str):
            raise ValueError("lineage.note must be a string")
    # 自动提交（2026-11-29 教师令折中案）：默认 false，签字闸不动。
    # 只做形状校验；「能不能真自动」由 autocommit 命令按条件判，⛔ 不在这里预判。
    if "auto_commit" in task and not isinstance(task["auto_commit"], bool):
        raise ValueError("auto_commit must be a boolean")
    if task.get("approval_policy") == "majority":
        commands = task.get("review_commands")
        reviewer_ids = task.get("reviewer_ids")
        if not isinstance(commands, list) or not 2 <= len(commands) <= 3:
            raise ValueError("majority approval requires 2 or 3 review_commands")
        if not isinstance(reviewer_ids, list) or len(reviewer_ids) != len(commands):
            raise ValueError("reviewer_ids must match review_commands")
        if (any(not isinstance(item, str) or not item.strip() for item in reviewer_ids)
                or len(set(reviewer_ids)) != len(reviewer_ids)):
            raise ValueError("reviewer_ids must be non-empty and unique")
        if (any(not isinstance(item, str) or not item.strip() for item in commands)
                or len(set(commands)) != len(commands)):
            raise ValueError("majority review commands must be non-empty and unique")
        # D5 可选身份层（2026-11-24 加，向后兼容：旧卡无这三字段照常加载）：
        # reviewer_models 与 reviewer_ids 一一对应；sailor_model 是实现器的 (provider, model)。
        # 校验只管字段形状——「是否同源」是运行时机械判（见 run_review_votes），⛔ 不在这里预判。
        reviewer_models = task.get("reviewer_models")
        if reviewer_models is not None:
            if not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids):
                raise ValueError("reviewer_models must correspond to reviewer_ids one-to-one")
            for item in reviewer_models:
                if (not isinstance(item, dict)
                        or not str(item.get("provider") or "").strip()
                        or not str(item.get("model") or "").strip()):
                    raise ValueError("reviewer_models entries must be dicts with non-empty provider and model")
        sailor_model = task.get("sailor_model")
        if sailor_model is not None:
            if (not isinstance(sailor_model, dict)
                    or not str(sailor_model.get("provider") or "").strip()
                    or not str(sailor_model.get("model") or "").strip()):
                raise ValueError("sailor_model must be a dict with non-empty provider and model")
        if task.get("require_model_selfreport") and (
                not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids)):
            raise ValueError("require_model_selfreport 需要 reviewer_models 与 reviewer_ids 一一对应（自报要有期望值可比）")
        # 独立性档位（1.13.0 加）：默认仍是跨厂商。⛔ 三档不是「松紧旋钮」，是三件不同的事：
        #   cross_vendor         不同厂商不同模型才算独立票（现状，唯一能声称「独立评审」的档）
        #   multi_session        同一 (provider, model) 允许多席，票有效但打标 same_vendor，
        #                        只有「全票一致」才放行；隔离 ≠ 独立，回执里写明不含跨厂商证据
        #   single_model_serial  单模型串行，评审只进回执与 result.md，不参与放行（等同务必人签字）
        policy = task.get("independence_policy", "cross_vendor")
        if policy not in {"cross_vendor", "multi_session", "single_model_serial"}:
            raise ValueError(
                "independence_policy must be cross_vendor, multi_session or single_model_serial")
        if policy in {"multi_session", "single_model_serial"}:
            # ⛔ 不给模型二元组就声明放宽 = 偷偷退化成「不作校验」，直接拒。
            if not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids):
                raise ValueError(
                    f"independence_policy={policy} 需要 reviewer_models 与 reviewer_ids 一一对应"
                    "（没有期望值就无从判同源，等于偷偷不校验）")
            if model_pair(sailor_model) is None:
                raise ValueError(
                    f"independence_policy={policy} 需要 sailor_model（不说实现器是谁，同源判定就没有参照）")
        if policy == "single_model_serial":
            pairs = {model_pair(item) for item in reviewer_models}
            if len(pairs) != 1:
                raise ValueError(
                    "independence_policy=single_model_serial 要求所有评审席同一 (provider, model)"
                    "（既然是单模型串行，⛔ 别混多厂商假装有独立性；那该用 cross_vendor）")
    # D5：自报开关本身的形状（不依赖 majority，非 majority 卡上给了也只会被忽略）
    if "require_model_selfreport" in task and not isinstance(task["require_model_selfreport"], bool):
        raise ValueError("require_model_selfreport must be a boolean")
    # 可选终局层（2026-11-23 加，向后兼容：旧卡无这两字段照常加载）
    if "goal" in task and (not isinstance(task["goal"], str) or not task["goal"].strip()):
        raise ValueError("goal must be a non-empty string")
    if "goal_check" in task:
        if not isinstance(task["goal_check"], str) or not task["goal_check"].strip():
            raise ValueError("goal_check must be a non-empty command string")
    # 可选反馈层（2026-11-23 加）
    if "feedback_command" in task:
        if not isinstance(task["feedback_command"], str) or not task["feedback_command"].strip():
            raise ValueError("feedback_command must be a non-empty command string")
    # 可选修复层（2026-11-23 加，L0）：第 2 次起改跑它；不给就只试一次
    if "fix_command" in task:
        if not isinstance(task["fix_command"], str) or not task["fix_command"].strip():
            raise ValueError("fix_command must be a non-empty command string")
    # 可选评审席（2026-11-23 加，L1）：2–3 条命令，只作分歧检测，⛔ 无通过权
    if "panel_commands" in task:
        if not isinstance(task["panel_commands"], list) or not task["panel_commands"]:
            raise ValueError("panel_commands must be a non-empty list")
        for command in task["panel_commands"]:
            if not isinstance(command, str) or not command.strip():
                raise ValueError("panel_commands entries must be non-empty command strings")
        if len(task["panel_commands"]) > 3:
            raise ValueError("panel_commands 最多 3 席（成本护栏）")
    if "flip_threshold" in task and int(task["flip_threshold"]) < 1:
        raise ValueError("flip_threshold must be >= 1")
    if "panel_budget" in task and int(task["panel_budget"]) < 1:
        raise ValueError("panel_budget must be >= 1 second")
    # 可选路由组（2026-11-23 加）：只作为 $AURORA_MODEL_GROUP 传给命令，本件不解释、不校验其含义
    if "model_group" in task:
        if not isinstance(task["model_group"], str) or not task["model_group"].strip():
            raise ValueError("model_group must be a non-empty string")
    # 用户规则的形状（2026-11-25 加，E 批）：白名单与保护路径是「用户规则」，
    # 一条空串会让 is_within 永远不命中（等于静默全拦），⛔ 不能等跑到一半才发现。
    for key in ("allowed_paths", "protected_paths"):
        value = task[key]
        if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError(f"{key} must be a list of non-empty path strings")
    validate_sources(task)
    # 可选禁区声明（2026-11-24 加，$AURORA_FORBIDDEN）：写「这活不许做的事」，⛔ 本件不解析、不进裁决。
    # 只验形状——它是一串给人/给评审命令看的自由文本，本件没有语义判断权。
    if "forbidden" in task:
        if not isinstance(task["forbidden"], list) or not task["forbidden"]:
            raise ValueError("forbidden must be a non-empty list")
        for item in task["forbidden"]:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("forbidden entries must be non-empty strings")


def cards_on_disk(repo):
    """盘上有几张卡（`tasks/<id>/task.json` 就是卡本体：定义与状态都在里面）。

    2026-11-27 加。病灶实证：索引 `.aurora/tasks.json` 一度只剩 16 张，而 `tasks/` 下
    有 19 张——`github-l4st-account-refit-p1`、`github-zojuta-lite-refit-p1`、
    `sync-zojuta-to-lite` 三张在索引里凭空消失，而盘上定义完完整整。
    后果不是「少看两行」：发船挑卡读的是索引，这三张会**静默不发**（禅院塔 §2.386）。
    """
    records = []
    for path in sorted((Path(repo) / DEFAULT_STORE / "tasks").glob("*/task.json")):
        try:
            record = read_json(path)
        except (OSError, ValueError):
            continue  # 坏文件跳过，⛔ 不因一张坏卡挡住整张列表
        if isinstance(record, dict) and record.get("id"):
            records.append(record)
    return records


def card_from_disk(repo, task_id):
    """索引里没有这张卡时，按盘上 `tasks/<id>/task.json` 取（并集口径的下半截）。

    2026-11-27 实测病灶：索引只剩 16 张、盘上 19 张，并行器按并集挑出了落在索引外的
    三张卡，可子进程 `run --task <id>` 只认索引 ⇒ 当场 exit=2「task not found」，
    发船日志上看起来像三张卡自己失败了。只把并集修在挑卡那一层是不够的：
    「挑得出」必须一路到「跑得动」。
    """
    path = Path(repo) / DEFAULT_STORE / "tasks" / task_id / "task.json"
    if not path.exists():
        return None
    try:
        record = read_json(path)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("id") == task_id else None


def indexed_cards(path):
    if not path.exists():
        return {}
    return {str(item["id"]): item for item in read_json(path).get("tasks") or []
            if isinstance(item, dict) and item.get("id")}


@contextlib.contextmanager
def _task_index_lock(repo):
    # intake、init 和提交后的索引同步锁同一份独立文件，避免原子替换丢掉另一方的更新。
    try:
        handle = filelock.open_locked(Path(repo) / DEFAULT_STORE / "tasks-index.lock")
    except filelock.LockBusy as exc:
        raise AuroraError("任务索引暂时无法锁定",
                          fix="等当前索引写入完成后重试", code=EXIT_LOCKED) from exc
    try:
        yield
    finally:
        filelock.release(handle)


def load_all_cards(repo, source=None):
    """索引 ∪ 盘上，按 id 去重（索引优先，盘上补缺）。

    为什么不是「只信索引」也不是「只信盘」：索引是卡集的正本，但它能被一次半途而废的
    重写弄丢条目（上面 `cards_on_disk` 记的那次）；盘上的 `task.json` 每条都是完整定义。
    两边并起来，⛔ 不会因为索引陈旧就静默漏卡，也⛔ 不会因为盘上多一个坏目录就多出一张卡。
    """
    index_path = Path(repo) / DEFAULT_STORE / ("tasks.json" if not source else source)
    try:
        by_id = indexed_cards(index_path)
    except (OSError, ValueError):
        by_id = {}
    for record in cards_on_disk(repo):
        by_id.setdefault(str(record["id"]), record)
    return [by_id[key] for key in sorted(by_id)]


def load_tasks(repo, source=None):
    store = repo / DEFAULT_STORE
    if source:
        source_path = Path(source)
        if not source_path.is_absolute():
            source_path = repo / source_path
    else:
        source_path = store / "tasks.json"
    if not source_path.exists():
        raise AuroraError(
            f"task file not found: {source_path}",
            fix=("这张卡集还没建。先跑 `init --file <你的卡集.json>`；"
                 "想先看流程就跑 `init --file tasks.example.json`（仓库里那份能直接跑通）"),
        )
    data = read_json(source_path)
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("task file must contain a tasks list")
    # 逐张校验，⛔ 一张坏卡拖死整库。坏卡保留在列表里并带 `_card_error`，
    # run 到它本人时明确拒绝；其它好卡照常加载／发船。
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            continue
        try:
            validate_task(task_with_default_roles(task, repo))
        except (TypeError, ValueError) as exc:
            task["_card_error"] = f"{type(exc).__name__}: {exc}"
            task["_card_error_index"] = index
    return source_path, tasks


def find_store_root(start):
    """从 start 向上找已有的 `.aurora`，返回那个仓库根；一路没有就返回 None。

    2026-11-27 加（D3）。病灶实证：在 `skills/<某技能>/` 目录下跑收卡，`--repo` 缺省是 `.`，
    于是静默在技能目录里开出一个平行库 `skills/天明渡Aurora/.aurora`，同一张卡被重复收录。
    人以为在操作主库，其实在操作一个刚生出来的小库——两条真值从此分叉。

    ⛔ 只读：不建目录、不迁移、不改任何既有库。找到就返回，找不到就 None（由调用方决定建不建）。
    """
    try:
        here = Path(start).resolve()
    except OSError:
        return None
    for candidate in [here, *here.parents]:
        if (candidate / DEFAULT_STORE).is_dir():
            return candidate
    return None


def task_dir(repo, task_id):
    # CLI 传进来的 id 也过同一道校验：status／clean 曾把 --task 直接拼进路径（2026-11-23 补）
    if not isinstance(task_id, str) or not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise AuroraError(
            f"invalid task id: {task_id!r}",
            fix="id 只能是不含 / \\ 和 .. 的非空字符串，例如 `fix-login-bug`",
        )
    return repo / DEFAULT_STORE / "tasks" / task_id


# 终态词表：靠岸后不再有推进，必须留一件可取的货。⛔ 与状态机无关，只决定「写不写 inbox」。
TERMINAL_STATES = ("ready_to_commit", "committed", "stuck", "failed", "cancelled")
# 强提醒词表：终态 + 阻塞态。⛔ 推进态（planning／implementing…）只入账不弹窗。
STRONG_STATES = TERMINAL_STATES + ("blocked",)


def _notify_err_summary(stderr_text, limit=200):
    """把子进程 stderr 压成一行摘要（≤limit 字符）。

    空 stderr 就返回空串——**不编造原因**；调用方在打给人看时自己补「无输出」。
    """
    text = " ".join(str(stderr_text or "").split())
    if not text:
        return ""
    return text[:limit]


def _run_notify_channel(command, timeout, method):
    """跑一条通知通道，返回 (method, rc, err, ms)。⛔ 任何异常都换算成 rc≠0，不许静默吞。

    为什么 rc 必须真：2026-12-01 实测 `.aurora/notifications.jsonl` 63 条有状态无结果——
    osascript 被 `except: pass` 包着，失败与成功在账上一模一样。人只看到「航次结束了但静默」，
    查账也查不出是「弹了没看见」还是「根本没弹」。
    """
    started = time.monotonic()
    try:
        proc = subprocess.run(command, timeout=timeout, capture_output=True, text=True)
    except subprocess.TimeoutExpired as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        err = _notify_err_summary(getattr(exc, "stderr", "") or "超时 %ss 未返回" % timeout)
        return method, 124, err, elapsed          # 124 ＝ coreutils timeout 的惯例码
    except (OSError, subprocess.SubprocessError) as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return method, 127, _notify_err_summary("%s: %s" % (type(exc).__name__, exc)), elapsed
    elapsed = int((time.monotonic() - started) * 1000)
    return method, int(proc.returncode), _notify_err_summary(proc.stderr), elapsed


def _notify_channels(task, state, reason, text):
    """按降级顺序给出要试的通道：osascript 先，AURORA_NOTIFY_CMD 后。

    ⛔ 两条都试、都记账：hook 是用户自己挂的跨设备通道，osascript 失败不代表 hook 也失败。
    """
    script_text = (text.replace("\\", "\\\\").replace('"', "'")
                   .replace("\n", " ").replace("\r", " "))
    channels = [("osascript", ["osascript", "-e",
                              'display notification "%s" with title "天明渡航次" sound name "Glass"'
                              % script_text], 5)]
    hook = os.environ.get("AURORA_NOTIFY_CMD")
    if hook:
        channels.append(("hook", [hook, task["id"], state, str(reason or "")], 10))
    return channels


def notify_result(task, state, reason=None, force=False):
    """算一次通知的记账结果（纯函数式：只读环境，不写盘）。

    返回 dict：strong／channels（每条 method/rc/err/ms）／method／rc／err／ms。
    `method` 取第一条 rc=0 的通道；全失败时取最后一条（最接近用户的那条）并保留其 rc/err。
    """
    strong = bool(force or state in STRONG_STATES)
    if not strong:
        return {"strong": False, "channels": [], "method": None, "rc": None, "err": None, "ms": None}
    text = "【天明渡 %s】%s%s" % (task.get("id"), state,
                                  ("｜" + str(reason)[:120]) if reason else "")
    results = []
    for method, command, timeout in _notify_channels(task, state, reason, text):
        name, rc, err, ms = _run_notify_channel(command, timeout, method)
        results.append({"method": name, "rc": rc, "err": err, "ms": ms})
    ok = next((item for item in results if item["rc"] == 0), None)
    chosen = ok or (results[-1] if results else None)
    return {"strong": True, "channels": results,
            "method": chosen["method"] if chosen else None,
            "rc": chosen["rc"] if chosen else None,
            "err": chosen["err"] if chosen else None,
            "ms": chosen["ms"] if chosen else None}


def strait_notify(repo, task, state, reason=None, force=False, event=None, detail=None):
    """状态变化走同一咽喉：推进态只入账，阻塞／终态／停滞才强提醒。

    2026-12-01（aurora-notify-p1）改：强提醒的**结果**也入账。旧版 osascript 与
    `AURORA_NOTIFY_CMD` 都被 `except: pass` 包着，失败与成功在账上一模一样——
    63 条记录有状态无结果，人只看到「航次结束了但静默」。现在每条记录带 `notify`：
    `method`／`rc`／`err`（摘要）／`ms`，失败时 rc≠0 且 err 非空。
    ⛔ 通知失败不阻断航次（显示层红线），但**必须留证据**；⛔ 用「多弹一次窗」代替记账。
    """
    result = notify_result(task, state, reason=reason, force=force)
    try:
        ledger = Path(repo) / ".aurora" / "notifications.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": utc_now(), "task_id": task["id"], "state": state,
                 "event": event or ("state_change" if result["strong"] else "progress"),
                 "reason": reason, "detail": detail, "pid": os.getpid(),
                 "notify": result}
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:  # 账本写不进去也不能让航次死，但要喊出来
        print("通知账本写入失败（%s）：%s" % (ledger, exc), file=sys.stderr, flush=True)
    if result["strong"] and result["rc"] not in (0, None):
        print("提醒未送达（%s rc=%s）：%s；航次照常，结果见 aurora inbox"
              % (result["method"], result["rc"], result["err"] or "无输出"),
              file=sys.stderr, flush=True)
    return result


# ── 降级取件口（2026-12-01，aurora-notify-p1）──────────────────────────────
# 痛处：航次靠岸后一切正常，但界面静默，只有打开 GUI 才知道完成。通知通道可能失败
# （见 strait_notify 的 `notify` 记账），GUI 可能没开——所以终态必须另有一件**可取的货**。
# `.aurora/inbox/<task_id>.json` 就是那个取件口：一卡一份，重复写幂等。
# ⛔ 只写 `.aurora/inbox/`，⛔ 不写 worktree、⛔ 不进正本 diff。
INBOX_DIR = "inbox"


def inbox_dir(repo):
    return Path(repo) / DEFAULT_STORE / INBOX_DIR


def inbox_path(repo, task_id):
    # 与 task_dir 同一道 id 校验：⛔ 不让 --task 拼进路径
    if not isinstance(task_id, str) or not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise AuroraError(
            f"invalid task id: {task_id!r}",
            fix="id 只能是不含 / \\ 和 .. 的非空字符串，例如 `fix-login-bug`",
        )
    return inbox_dir(repo) / (task_id + ".json")


def write_inbox(repo, task, state, reason=None, detail=None):
    """终态落一份取件单；非终态不写。返回写下的记录（没写就返回 None）。

    幂等三条（acceptance 底线二）：
      ① 同卡重复终态**不产生第二份**——固定路径 `<task_id>.json`，写的是同一份；
      ② 内容更新为最新 ts／state／reason；
      ③ `read` 状态保留——已读过的卡再靠岸一次，仍是已读（⛔ 不把读过的货重新标未读）。
    """
    if state not in TERMINAL_STATES:
        return None
    path = inbox_path(repo, task.get("id"))
    prior = {}
    try:
        if path.is_file():
            loaded = read_json(path)
            if isinstance(loaded, dict):
                prior = loaded
    except (OSError, ValueError):
        prior = {}
    attempts = None
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    if isinstance(evidence.get("attempts"), list):
        attempts = len(evidence["attempts"])
    elif isinstance(task.get("attempts"), list):
        attempts = len(task["attempts"])
    record = {
        "task_id": task.get("id"),
        "name": task.get("name") or prior.get("name"),
        "state": state,
        "ts": utc_now(),
        "reason": reason if reason is not None else (evidence.get("reason") or prior.get("reason")),
        "detail": detail if detail is not None else prior.get("detail"),
        "attempts": attempts if attempts is not None else prior.get("attempts"),
        "voyage_code": task.get("voyage_code") or prior.get("voyage_code"),
        "read": bool(prior.get("read")),
        "read_at": prior.get("read_at"),
        "first_ts": prior.get("first_ts") or utc_now(),
    }
    write_json(path, record)
    return record


def read_inbox(repo):
    """列出全部取件单（含已读）；坏文件跳过并在 stderr 说一声，⛔ 不静默丢。"""
    directory = inbox_dir(repo)
    if not directory.is_dir():
        return []
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            item = read_json(path)
        except (OSError, ValueError) as exc:
            print("取件单读不出（%s）：%s" % (path.name, exc), file=sys.stderr, flush=True)
            continue
        if isinstance(item, dict) and item.get("task_id"):
            records.append(item)
    records.sort(key=lambda item: str(item.get("ts") or ""), reverse=True)
    return records


def mark_inbox_read(repo, task_id=None):
    """清读：给了 task_id 只清那一张，否则全清。返回被标已读的卡 id 列表。"""
    targets = [inbox_path(repo, task_id)] if task_id else sorted(inbox_dir(repo).glob("*.json"))
    marked = []
    for path in targets:
        try:
            item = read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(item, dict) or not item.get("task_id"):
            continue
        if item.get("read"):
            continue
        item["read"] = True
        item["read_at"] = utc_now()
        write_json(path, item)
        marked.append(item["task_id"])
    return marked


def cmd_inbox(repo, as_json=False, read=False, task_id=None):
    """`aurora inbox`：列未读；`--read [--task <id>]`：清读。⛔ 只读写 .aurora/inbox/。"""
    if read:
        marked = mark_inbox_read(repo, task_id)
        if as_json:
            print(json.dumps({"marked": marked, "count": len(marked)}, ensure_ascii=False, indent=2))
        else:
            print("已清读 %d 张：%s" % (len(marked), "、".join(marked)) if marked
                  else "没有未读的取件单")
        return EXIT_OK
    records = read_inbox(repo)
    unread = [item for item in records if not item.get("read")]
    if as_json:
        print(json.dumps({"unread": unread, "count": len(unread),
                          "total": len(records)}, ensure_ascii=False, indent=2))
        return EXIT_OK
    if not unread:
        print("没有未读的取件单（已取件 %d 张；`aurora inbox --read` 可全清）" % len(records)
              if records else "没有取件单：还没有卡靠岸")
        return EXIT_OK
    print("未读取件单 %d 张（`aurora inbox --read --task <id>` 清读）" % len(unread))
    for item in unread:
        print("%s\t%s\t%s\t%s" % (item.get("task_id"), item.get("state"), item.get("ts"),
                                   item.get("reason") or "—"))
    return EXIT_OK


def task_state_now(repo, task_id):
    """只读地取一张卡现在的 (state, record)；卡不存在返回 (None, {})。⛔ 不建目录不写盘。"""
    path = task_dir(repo, task_id) / "task.json"
    try:
        record = read_json(path)
    except (OSError, ValueError):
        return None, {}
    if not isinstance(record, dict):
        return None, {}
    return str(record.get("state") or "pending"), record


def cmd_wait(repo, task_id, timeout=3600.0, interval=5.0, as_json=False):
    """`aurora wait --task <id>`：阻塞到终态。只读——⛔ 不 build、⛔ 不 run、⛔ 不写状态。

    退出码：已是终态立即 0；等到终态 0；超时 4（EXIT_WAIT_TIMEOUT）；卡不存在 2。
    `--interval` 有下限 1s（acceptance 底线三）：⛔ 忙等。
    """
    interval = max(1.0, float(interval))
    timeout_seconds = max(0.0, float(timeout))
    started = time.monotonic()
    deadline = started + timeout_seconds
    state, record = task_state_now(repo, task_id)
    if state is None:
        raise AuroraError(
            f"task not initialized: {task_id}",
            fix="先 `aurora status` 看有哪些卡；没跑过 run 的卡没有 task.json",
        )
    measure_wait = timeout_seconds > 0 and state not in TERMINAL_STATES
    while state not in TERMINAL_STATES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
        state, record = task_state_now(repo, task_id)
        if state is None:
            break
    waited = round(time.monotonic() - started, 1) if measure_wait else 0.0
    if state in TERMINAL_STATES:
        reason = ((record.get("evidence") or {}).get("reason")
                  if isinstance(record.get("evidence"), dict) else None)
        if as_json:
            print(json.dumps({"task": task_id, "state": state, "reason": reason,
                              "waited_s": waited, "terminal": True},
                             ensure_ascii=False, indent=2))
        else:
            print("状态 %s%s" % (state, ("（%s）" % reason) if reason else ""))
        return EXIT_OK
    reason = ((record.get("evidence") or {}).get("reason")
              if isinstance(record.get("evidence"), dict) else None)
    if as_json:
        print(json.dumps({"task": task_id, "state": state, "reason": reason,
                          "waited_s": waited, "terminal": False,
                          "timeout_s": timeout}, ensure_ascii=False, indent=2))
        return EXIT_WAIT_TIMEOUT
    print("状态 %s%s" % (state or "未知", ("（%s）" % reason) if reason else ""))
    print("未到终态（等了 %gs，上限 %gs）。建议：aurora status --task %s 看卡在哪；"
          "aurora logs --task %s --tail 20 看最后几行；要接着等就加大 --timeout"
          % (waited, float(timeout), task_id, task_id))
    return EXIT_WAIT_TIMEOUT


def process_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def process_matches(pid, task_id):
    if not process_alive(pid):
        return False
    try:
        proc = subprocess.run(["ps", "-ww", "-p", str(int(pid)), "-o", "command="],
                              capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return False
    command = proc.stdout or ""
    return proc.returncode == 0 and "aurora.py" in command and str(task_id) in command


def launch_detached(repo, task_id, cost=None, resume=False, rework=False, as_json=False, no_view=False):
    """新会话＋脱离 stdio 发船；调用方被杀不带走引擎与监视器。"""
    directory = task_dir(repo, task_id)
    if not (directory / "task.json").is_file():
        raise AuroraError(f"task not initialized: {task_id}")
    evidence = directory / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    metadata_path = evidence / "launch.json"
    try:
        launch_lock = filelock.open_locked(directory / ".launch.lock", blocking=False)
    except filelock.LockBusy:
        raise AuroraError(f"{task_id} 已有独立发船器正在登记",
                          fix="等启动器写完 launch.json 后再看状态", code=EXIT_LOCKED)
    try:
        prior = read_json(metadata_path) if metadata_path.is_file() else {}
        if not isinstance(prior, dict):
            prior = {}
        task_live = False
        try:
            task_lock = filelock.open_locked(directory / ".lock", blocking=False)
        except filelock.LockBusy:
            task_live = True
        else:
            filelock.release(task_lock)
        live_pids = [pid for pid in (prior.get("engine_pid"), prior.get("watcher_pid"))
                     if process_matches(pid, task_id)]
        if task_live or live_pids:
            detail = "PID %s" % live_pids[0] if live_pids else "run 锁"
            raise AuroraError(f"{task_id} 已有独立引擎在跑（{detail}）",
                              fix="先看 `aurora logs --task %s`，不要重复发船" % task_id,
                              code=EXIT_LOCKED)
        task_path = directory / "task.json"
        task_record = read_json(task_path)
        ledger_record = read_json(directory / "ledger.json") if (directory / "ledger.json").is_file() else {}
        previous_run = task_record.get("current_run") or {}
        episode = ledger_record.get("episode") or previous_run.get("episode") or 1
        launch_id = runtime_policy.new_decision_id()
        resumed_identity = (
            runtime_policy.resumed_run_identity(
                task_id, previous_run, episode, launch_id=launch_id)
            if resume and not rework else None
        )
        launch_identity = resumed_identity or runtime_policy.new_run_identity(
            task_id, episode, run_id=launch_id, launch_id=launch_id)
        launch_identity["episode"] = launch_identity["episode_id"]
        metadata = {"task_id": task_id, "engine_pid": None, "watcher_pid": None,
                    "started_at": utc_now(), "task_mtime_ns": task_path.stat().st_mtime_ns,
                    "command": None, "log": None, "status": "starting",
                    **launch_identity}
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        log_path = directory / "logs" / ("launch-%s.log" % stamp)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        script = str(Path(__file__).resolve())
        command = [sys.executable, script, "--repo", str(Path(repo).resolve()), "run", "--task", task_id]
        if cost is not None:
            command += ["--cost", str(cost)]
        if resume:
            command.append("--resume")
        if rework:
            command.append("--rework")
        if as_json:
            command.append("--json")
        if no_view:
            command.append("--no-view")
        env = dict(os.environ)
        env["AURORA_LAUNCH_FILE"] = str(metadata_path)
        env["AURORA_LAUNCH_ID"] = launch_id
        env["AURORA_RUN_ID"] = launch_identity["run_id"]
        env["AURORA_EPISODE"] = str(episode)
        env["AURORA_RUN_STARTED_AT"] = str(launch_identity["started_at"])
        env["AURORA_ATTEMPT_ID"] = str(launch_identity["attempt_id"])
        env["AURORA_POLICY_VERSION"] = str(launch_identity["policy_version"])
        metadata["command"] = command
        metadata["log"] = str(log_path)
        write_json(metadata_path, metadata)
        with log_path.open("ab") as output:
            engine = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                      stderr=subprocess.STDOUT, start_new_session=True,
                                      close_fds=True, env=env)
        metadata["engine_pid"] = engine.pid
        metadata["status"] = "running"
        write_json(metadata_path, metadata)
        watch_command = [sys.executable, script, "--repo", str(Path(repo).resolve()),
                         "watch", "--task", task_id, "--pid", str(engine.pid)]
        watch_log = log_path.with_suffix(".watch.log")
        with watch_log.open("ab") as output:
            watcher = subprocess.Popen(watch_command, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True,
                                       close_fds=True, env=env)
        metadata["watcher_pid"] = watcher.pid
        write_json(metadata_path, metadata)
    finally:
        filelock.release(launch_lock)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and engine.poll() is None:
        try:
            current_mtime = (directory / "task.json").stat().st_mtime_ns
        except OSError:
            current_mtime = metadata["task_mtime_ns"]
        if current_mtime != metadata["task_mtime_ns"]:
            break
        time.sleep(0.05)
    if engine.poll() is not None:
        metadata["status"] = "exited"
        metadata["exit"] = engine.returncode
        metadata["finished_at"] = utc_now()
        write_json(metadata_path, metadata)
        tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
        raise AuroraError("独立引擎启动后立即退出（rc=%s）：%s" % (engine.returncode, " / ".join(tail)),
                          fix="完整日志：%s" % log_path)
    payload = dict(metadata, healthy=True)
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("%s 已独立发船：engine PID %s，watcher PID %s" % (task_id, engine.pid, watcher.pid))
        print("日志  %s" % log_path)
        print("状态  aurora --repo %s status --task %s" % (Path(repo).resolve(), task_id))
        print("跟踪  aurora --repo %s watch --task %s --follow" % (Path(repo).resolve(), task_id))
        # 开船打印地址（2026-12-01，aurora-notify-p1）：--detach 也是开船，同样要给人地址。
        # ⛔ 不静默略过：--no-view 时明确打一行说没启 GUI。
        # 2026-12-01 补（用户实测「192.168.0.67 失效」）：非 detach 的 run 会 ensure_view，
        # 唯独 detach 只打印不算起 ⇒ 打印出来的地址背后根本没有服务。这里先真起／复用一页，
        # 再让 print_view_addresses 判活后报地址；起不来只警告，⛔ 不阻断发船。
        if no_view:
            print_view_skipped()
        else:
            try:
                from aurora_view import ensure_view
                ensure_view(repo, task_id, open_browser=False)
            except Exception as exc:
                print("航海日志 GUI 未启动（不影响发船）：%s" % exc, file=sys.stdout, flush=True)
            print_view_addresses(repo, task_id)
    return EXIT_OK


def print_view_skipped(stream=None):
    """`--no-view` 时那一行：⛔ 不能静默略过，否则人不知道界面在哪里。"""
    print("未启动航海日志 GUI（--no-view）：结果看 `aurora inbox`，或 `aurora view --task <id>` 再开",
          file=stream or sys.stdout, flush=True)


def print_view_addresses(repo, task_id=None, stream=None):
    """开船时打印本机／局域网地址（复用 aurora_view.print_view_links，⛔ 不另算一套）。

    2026-12-01 加（用户实测「192.168.0.67 失效？」）：**先确认真有一只页在监听再报地址**。
    旧版只算 URL、不查服务，于是 --detach 开船打出一串漂亮地址、实际 8870 早没人监听，
    人点开是 000／连不上，还以为网络或 IP 坏了（实测：IP 没变，是查看器没起）。
    口径：起得来 ⇒ 照旧打地址并补一行「存活已确认」；起不来 ⇒ 明说地址不可用＋怎么补开，
    ⛔ 不再打印一个点不开的地址。显示层失败仍不阻断航次裁决。
    """
    out = stream or sys.stdout
    try:
        from aurora_view import print_view_links, PREFERRED_PORT, _probe_view
    except Exception as exc:  # 显示层红线：拿不到就明说，⛔ 不影响 run
        print("航海日志 GUI 地址不可用（%s）" % exc, file=out, flush=True)
        return False
    port = PREFERRED_PORT
    env_port = os.environ.get("AURORA_VIEW_PORT", "").strip()
    if env_port.isdigit():
        port = int(env_port)
    bind_host = os.environ.get("AURORA_VIEW_HOST", "").strip() or "0.0.0.0"
    # 判活：健康面带 repo 名，确认「这个口有页、而且是我这个仓的页」，不是别人占的口。
    alive = False
    try:
        alive = _probe_view(Path(repo).expanduser().resolve(), port) is not None
    except Exception:
        alive = False
    if not alive:
        print("航海日志 GUI 地址此刻不可用：%d 口无人监听（查看器没起或已退出）" % port,
              file=out, flush=True)
        print("　补开：aurora --repo %s view --task %s" % (Path(repo).resolve(), task_id or "<id>"),
              file=out, flush=True)
        print("　（本轮航次不受影响：GUI 是只读展示层，⛔ 不参与裁决）", file=out, flush=True)
        return False
    try:
        print_view_links(port, task_id, bind_host=bind_host, stream=out)
    except Exception as exc:
        print("航海日志 GUI 地址不可用（%s）" % exc, file=out, flush=True)
        return False
    print("　存活已确认：/api/health 就绪（%d 口，仓 %s）" % (port, Path(repo).name),
          file=out, flush=True)
    return True


def watch_task(repo, task_id, pid=None, follow=False, interval=5.0):
    """监视状态、心跳与引擎死亡；只通知和输出，不替航次裁决。"""
    directory = task_dir(repo, task_id)
    notifications = Path(repo) / ".aurora" / "notifications.jsonl"
    offset = notifications.stat().st_size if follow and notifications.is_file() else 0
    last_state = None
    last_activity = 0.0
    previous_record = {}
    launch_path = Path(os.environ.get("AURORA_LAUNCH_FILE") or "")
    launch_baseline = None
    expected_launch_id = os.environ.get("AURORA_LAUNCH_ID") or None
    if launch_path.is_file():
        try:
            launch = read_json(launch_path)
            if isinstance(launch, dict):
                launch_baseline = launch.get("task_mtime_ns")
                expected_launch_id = expected_launch_id or launch.get("launch_id")
        except (OSError, ValueError):
            pass
    if not expected_launch_id:
        try:
            startup_record = read_json(directory / "task.json")
            startup_run = startup_record.get("current_run") if isinstance(startup_record, dict) else None
            startup_launch = startup_run.get("launch_id") if isinstance(startup_run, dict) else None
            startup_state = str(startup_record.get("state") or "pending") if isinstance(startup_record, dict) else "pending"
            if startup_launch and startup_state not in {"stuck", "ready_to_commit", "committed", "cancelled"}:
                expected_launch_id = str(startup_launch)
        except (OSError, ValueError):
            pass
    if not expected_launch_id:
        print("watch 未绑定当前 launch_id；拒绝把旧终态当成本次完成。"
              "请用 status 查看既有结果，或从本次发船进程启动 watch。", file=sys.stderr)
        return EXIT_FAIL
    if launch_baseline is None:
        try:
            launch_baseline = (directory / "task.json").stat().st_mtime_ns
        except OSError:
            print("watch 无法建立 task.json 写入基线；拒绝把旧终态当成本次完成。", file=sys.stderr)
            return EXIT_FAIL
    stall_seconds = max(60.0, float(os.environ.get("AURORA_STALL_NOTIFY_SECONDS", "1800")))
    stall_reported = False
    while True:
        task_path = directory / "task.json"
        try:
            current_mtime = task_path.stat().st_mtime_ns
            record = read_json(task_path)
            if not isinstance(record, dict):
                raise ValueError("task.json is not an object")
        except FileNotFoundError:
            current_mtime = None
            record = {}
        except (OSError, ValueError):
            current_mtime = None
            record = previous_record
        if isinstance(record, dict):
            previous_record = record
        state = str(record.get("state") or "pending")
        activity_paths = [directory / "task.json", directory / "loop.log",
                          directory / "evidence" / "events.jsonl"]
        activity = max((p.stat().st_mtime for p in activity_paths if p.is_file()), default=0.0)
        if activity != last_activity:
            last_activity = activity
            stall_reported = False
        if follow and notifications.is_file():
            with notifications.open("rb") as stream:
                stream.seek(offset)
                for raw in stream:
                    try:
                        item = json.loads(raw)
                    except ValueError:
                        continue
                    if item.get("task_id") == task_id:
                        print(json.dumps(item, ensure_ascii=False), flush=True)
                offset = stream.tell()
        current_run = record.get("current_run")
        record_launch_id = current_run.get("launch_id") if isinstance(current_run, dict) else None
        if state != last_state:
            last_state = state
            if follow:
                print(json.dumps({"event": "state", "task_id": task_id, "state": state,
                                  "launch_id": record_launch_id, "at": utc_now()}, ensure_ascii=False), flush=True)
        fresh_write = (current_mtime is not None and launch_baseline is not None
                       and current_mtime != launch_baseline)
        launch_matches = bool(expected_launch_id and record_launch_id == expected_launch_id)
        if state in {"stuck", "ready_to_commit", "committed", "cancelled"} and fresh_write and launch_matches:
            return EXIT_OK
        if pid is not None and not process_matches(pid, task_id):
            reason = "engine_interrupted"
            strait_notify(repo, record or {"id": task_id}, state, reason=reason,
                          force=True, event=reason,
                          detail="engine PID %s 已退出，航次仍停在 %s" % (pid, state))
            if follow:
                print(json.dumps({"event": reason, "task_id": task_id, "state": state,
                                  "pid": pid, "at": utc_now()}, ensure_ascii=False), flush=True)
            return EXIT_FAIL
        if activity and time.time() - activity > stall_seconds and not stall_reported:
            reason = "stage_stalled"
            strait_notify(repo, record or {"id": task_id}, state, reason=reason,
                          force=True, event=reason,
                          detail="%ss 无阶段心跳；未判死，请查 logs" % int(stall_seconds))
            stall_reported = True
            if follow:
                print(json.dumps({"event": reason, "task_id": task_id, "state": state,
                                  "silent_seconds": int(time.time() - activity),
                                  "at": utc_now()}, ensure_ascii=False), flush=True)
        time.sleep(interval)


def preserve_execution_overrides(record, task, prior, previous_declaration, *, extra_fields=()):
    """声明可更新，叶卡上单独调整过的执行配置继续使用。"""
    declared = previous_declaration or {}
    # 索引缺卡时会从叶卡补回整条运行记录。这种副本无法证明字段来自原声明。
    if "state" in declared and "updated_at" in declared:
        declared = {}
    for field in ("implement_command", "fix_command", "sailor_model") + extra_fields:
        if field not in prior:
            continue
        # 更新声明时只替换仍与旧索引声明一致的值；省略即恢复船员默认。
        if field in declared and prior[field] == declared[field]:
            if task.get(field) is None:
                record.pop(field, None)
        else:
            record[field] = prior[field]


def _notify_saved_task(repo, record, prior):
    # 所有状态变化入广播账；阻塞／终态才发系统强提醒。
    state = record["state"]
    evidence = record.get("evidence")
    reason = evidence.get("reason") if isinstance(evidence, dict) else None
    try:
        changed = state != prior.get("state") or (
            isinstance(evidence, dict) and reason != (prior.get("evidence") or {}).get("reason"))
        strait_notify(repo, record, state, reason=reason,
                      event="state_change" if changed else "state_refresh")
    except Exception:
        pass


def save_task(repo, task, state, evidence=None, worktree=None, branch=None, clear_worktree=False,
              *, previous_declaration=None, deferred_notifications=None):
    directory = task_dir(repo, task["id"])
    directory.mkdir(parents=True, exist_ok=True)
    # ⛔ **盘上 per-task 是真源，索引只补缺**（2026-11-28 实测）：
    # `record = dict(task)` 直接拿传入的 task 当底，而那个 task 往往是从**索引**
    # （.aurora/tasks.json）读的旧声明，于是盘上已经推进过的字段被旧值盖回去：
    #   - worktree/branch 被写成 None ⇒ resume 报 `worktree already exists`；
    #   - max_attempts 被写回 2 ⇒ 人明明改到 4，仍判「已达上限 2/2」卡死。
    # 现在先读盘上旧记录当底，再用传入 task 覆盖——索引里没有的字段不会丢，
    # 盘上推进过的值也不会被索引旧值抹掉。
    prior = {}
    prior_path = directory / "task.json"
    if prior_path.exists():
        try:
            prior = read_json(prior_path) or {}
        except (json.JSONDecodeError, ValueError, OSError):
            prior = {}
    record = dict(prior)
    record.update({k: v for k, v in task.items() if v is not None})
    preserve_execution_overrides(record, task, prior, previous_declaration)
    if "voyage_code" in prior:
        record["voyage_code"] = prior["voyage_code"]
    record["id"] = task["id"]
    record["state"] = state
    record["updated_at"] = utc_now()
    if evidence is not None:
        record["evidence"] = (
            enrich_stuck(dict(evidence), state=state) if isinstance(evidence, dict) else evidence
        )
    # ⛔ 「不覆盖」与「清空」是两件事，必须分开表达（2026-11-28 实测）：
    # 旧版靠 `worktree=None` 兼作两者，而 `record = dict(task)` 又把 task 里的 None 当值搬进来，
    # 于是「不覆盖」变成「覆盖成 None」（浮龟卡 worktree 被抹掉）。
    # 现在：None ＝ 不覆盖；要清空就显式传 `clear_worktree=True`。
    if clear_worktree:
        record["worktree"] = None
        record["branch"] = None
    else:
        if worktree is not None:
            record["worktree"] = worktree
        if branch is not None:
            record["branch"] = branch
    write_json(directory / "task.json", record)
    if not record.get("voyage_code"):
        record["voyage_code"] = voyage_code(directory)
        task["voyage_code"] = record["voyage_code"]
        write_json(directory / "task.json", record)
    if state in ("stuck", "ready_to_commit", "committed", "cancelled"):
        try:
            executor_layer.append_event(
                directory, "exit", attempt=len((record.get("evidence") or {}).get("attempts") or []) or None,
                name="state=%s" % state, exit_code=None,
                tail=(record.get("evidence") or {}).get("reason") or state,
                task_id=record.get("id"),
                episode_id=(record.get("current_run") or {}).get("episode_id", (record.get("current_run") or {}).get("episode")),
                launch_id=(record.get("current_run") or {}).get("launch_id"),
                run_id=(record.get("current_run") or {}).get("run_id"),
                attempt_id=(record.get("current_run") or {}).get("attempt_id"),
                policy_version=(record.get("current_run") or {}).get("policy_version"),
                evidence_bundle_hash=(record.get("evidence") or {}).get("fingerprint"),
            )
        except Exception as exc:
            log(directory, "exit event failed: %s" % exc)
    if deferred_notifications is not None and state in STRONG_STATES:
        deferred_notifications.append((record, prior))
    else:
        _notify_saved_task(repo, record, prior)
    # 终态落取件单（2026-12-01，aurora-notify-p1）：通知可能失败、GUI 可能没开，
    # 所以终态必须另有一件可取的货。⛔ 失败不阻断航次（显示层红线），但要说一声。
    if state in TERMINAL_STATES:
        try:
            write_inbox(repo, record, state,
                        reason=(record.get("evidence") or {}).get("reason")
                        if isinstance(record.get("evidence"), dict) else None)
        except Exception as exc:
            print("取件单写入失败（%s）：%s" % (task["id"], exc), file=sys.stderr, flush=True)
    return directory


def init(repo, source, force=False):
    """把一份卡集铺进库。

    2026-11-27 加收卡守卫（D1）。病灶实证：2026-11-26 10:48:47Z 一次批量 `init`
    把 `geo-parity-p0`／`hello-aurora` 从 `ready_to_commit` 重置回 `pending`，
    并抹掉 `evidence`／`origin`——而 `loop` 历史还留着。卡看着像没跑过，账却对不上。

    现在的规矩（与 `intake` 同一条）：
      - 已在库的 id：⛔ 不再无条件 `save_task(pending)`；保留 state／evidence／origin／
        worktree／branch，只把卡定义里的其它字段更新过去。
      - 确要重收：显式 `--force`，且**仅限 pending**（跑过、签过字的卡连 --force 也不重置）。
      - 新卡：照旧铺 `pending`。
      - 校验复用 `validate_task` ＋ `preflight_refusals`，⛔ 不另写第二套。

    ⛔ `init` 不是重置按钮。要重跑一张卡用 `run --rework`；要把卡退回 pending 是改真值，
    得人自己动手并说清理由，不该由一次批量铺卡顺手做掉。
    """
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = repo / source_path
    index_path = repo / DEFAULT_STORE / "tasks.json"
    # 普通输入先校验；用索引本身铺卡时，在锁内取它的最新内容。
    tasks = None if source_path.resolve() == index_path.resolve() else _load_init_tasks(repo, source_path)
    # 身份探测可能调用 git；只在索引锁外准备权重，锁内从持久池分配。
    ship_weights = vessel_weights()
    deferred_notifications = []
    try:
        with _task_index_lock(repo):
            if tasks is None:
                tasks = _load_init_tasks(repo, source_path)
            return _init_task_index(repo, tasks, force, ship_weights, deferred_notifications)
    finally:
        for record, prior in deferred_notifications:
            _notify_saved_task(repo, record, prior)


def _load_init_tasks(repo, source_path):
    _, tasks = load_tasks(repo, str(source_path))
    # init 是显式铺卡动作：坏卡当场拒，⛔ 把 `_card_error` 藏进库。
    # 与 run 的「只拦坏卡本人」不冲突：入库要干净，运行要隔离。
    _invalid = [t for t in tasks if isinstance(t, dict) and t.get("_card_error")]
    if _invalid:
        raise AuroraError(
            "；".join(f"{t.get('id')}: {t['_card_error']}" for t in _invalid),
            fix="先修卡定义再 init；运行期单张坏卡不会拖死其它卡")
    return tasks


def _init_task_index(repo, tasks, force, ship_weights, deferred_notifications):
    store = repo / DEFAULT_STORE

    # 已在库的卡：以**盘上** `tasks/<id>/task.json` 为准（state／evidence 的真源就在那里），
    # 索引只用来补「盘上没但索引里有」的条目。⛔ 反过来用索引当 prior，会把 state／evidence
    # 当成「本来就没有」而静默抹掉——那正是 D1 要防的病，只是换了个入口。
    try:
        declarations = indexed_cards(store / "tasks.json")
    except (OSError, ValueError):
        declarations = {}
    existing = dict(declarations)
    for record in cards_on_disk(repo):
        if isinstance(record, dict) and record.get("id"):
            existing[str(record["id"])] = record

    kept, retaken, fresh, refused, warned_new = [], [], [], [], []
    merged = []
    for task in tasks:
        task_id = str(task.get("id"))
        prior = existing.get(task_id)
        if prior is None:
            # 新卡：复用 intake 的 `preflight_refusals` 算一遍，但**只警告不拒收**。
            # ⛔ 为什么不在 init 硬拒（与 intake 的一处有意差异）：`init` 是整批铺卡集，
            # 一张卡预检不过就把整批拦下来，是改坏既有行为（底线二）；而且「预检拒」
            # 本身就是 `run` 要落成 receipt 的一种停因（`preflight_refused`），
            # 在 init 就拦掉等于让那条路永远跑不到。收单张卡的硬拒在 `intake`。
            blocking, _warnings = preflight_refusals(task, repo=repo)
            if blocking:
                warned_new.append((task_id, "；".join(
                    "{}：{}".format(item["code"], item["detail"]) for item in blocking)))
            fresh.append(task_id)
            merged.append(dict(task))
            continue
        # 已在库：先看它现在到底跑到哪了（以 per-task task.json 为准）。
        try:
            prior_state = state_of(repo, task_id)
        except Exception:
            prior_state = "unknown"
        if force and prior_state == "pending":
            retaken.append(task_id)
            merged.append(dict(task))
            continue
        # 保留航行史，只把卡定义更新过去；⛔ 不碰 state／evidence／origin／worktree／branch。
        record = dict(task)
        for field in ("state", "evidence", "origin", "worktree", "branch", "commit",
                      "updated_at", "vessel", "voyage_code", "current_run"):
            if field in prior:
                record[field] = prior[field]
        # 已开航的工作树由 Git 实际创建，刷新声明不能改写它的模式和范围。
        extra_overrides = ()
        if prior_state != "pending":
            for field in ("worktree_mode", "worktree_sparse_scope"):
                task.pop(field, None)  # 索引只记声明，续跑从叶卡读取实际选择。
                if field in prior:
                    record[field] = prior[field]
                else:
                    record.pop(field, None)
            extra_overrides = ("max_attempts",)
        preserve_execution_overrides(record, task, prior, declarations.get(task_id),
                                     extra_fields=extra_overrides)
        if "origin" in prior:
            task["origin"] = prior["origin"]
        kept.append((task_id, prior_state))
        merged.append(record)

    # 先更新参与卡的叶记录，最后发布声明。中途重试仍能读到原声明。
    for task in merged:
        task_id = str(task["id"])
        if task_id in retaken:
            save_task(repo, task, "pending", previous_declaration=declarations.get(task_id))
            declarations[task_id] = task
        elif task_id in fresh:
            task["vessel"] = allocate_vessel(repo, task, weights=ship_weights)
            save_task(repo, task, "pending")
        else:
            directory = task_dir(repo, task_id)
            if (directory / "task.json").exists():
                if not task.get("voyage_code"):
                    task["voyage_code"] = voyage_code(directory)
                write_json(directory / "task.json", task)
            else:
                save_task(repo, task, task.get("state") or "pending",
                          deferred_notifications=deferred_notifications)

    # 单卡保留其它声明，缺项才从叶卡补回；整批铺卡的索引仍按原文件替换。
    index_tasks = tasks
    if len(tasks) == 1:
        by_id = dict(existing)
        by_id.update(declarations)
        by_id[str(tasks[0]["id"])] = tasks[0]
        index_tasks = [by_id[key] for key in sorted(by_id)]
        if not retaken:
            for card in index_tasks:
                if not (task_dir(repo, card["id"]) / "task.json").exists():
                    save_task(repo, dict(card), card.get("state") or "pending",
                              deferred_notifications=deferred_notifications)
    write_json(store / "tasks.json", {"tasks": index_tasks})

    if kept:
        detail = "、".join("{}（{}）".format(tid, st) for tid, st in kept)
        print("保留 {} 张已在库的卡，未重置：{}".format(len(kept), detail))
    if retaken:
        print("重收 {} 张（--force，原本是 pending）：{}".format(len(retaken), "、".join(retaken)))
    for task_id, why in warned_new:
        print("⚠️ {} 预检会拒（已铺 pending，run 时才停）：{}".format(task_id, why), file=sys.stderr)
    for task_id, why in refused:
        print("拒 {}：{}".format(task_id, why), file=sys.stderr)
    if refused:
        print("INIT 铺 {} 张，拒 {} 张".format(len(merged) - len(refused), len(refused)))
        return 1
    return 0


INBOX = Path("cards") / "inbox"


SKILLS_ROOT = SKILL_ROOT.parent      # 本技能所在的技能库（`skills/`）
CHAIN_MODE_DEFAULT = "scan"          # scan＝扫本地库；manifest＝只认清单（发布包）；off＝不挂


def skills_root_now():
    return Path(os.environ.get("AURORA_SKILLS_ROOT") or SKILLS_ROOT)


def chain_mode_now():
    mode = os.environ.get("AURORA_CHAIN_MODE") or CHAIN_MODE_DEFAULT
    if mode not in ("scan", "manifest", "off"):
        raise AuroraError("AURORA_CHAIN_MODE={!r} 不认".format(mode),
                          fix="只认 scan（扫本地库）／manifest（只认发布包清单）／off（不挂）")
    return mode


def chain_for(task, mode=None, root=None):
    """这张卡该挂哪几件技能。只读索引、只做路径与名字命中，⛔ 不调模型。"""
    mode = mode or chain_mode_now()
    if mode == "off" or task.get("skills"):
        return [], root or skills_root_now()
    root = Path(root or skills_root_now())
    return skillchain.match(task, skillchain.index(root, mode)), root


def state_of(repo, task_id):
    """这张卡现在到哪了：以 per-task `task.json` 为准，没有就按索引里的 state，再没有当 pending。"""
    record = repo / DEFAULT_STORE / "tasks" / str(task_id) / "task.json"
    if record.exists():
        try:
            return json.loads(record.read_text(encoding="utf-8")).get("state") or "pending"
        except (OSError, json.JSONDecodeError):
            return "unknown"
    index = repo / DEFAULT_STORE / "tasks.json"
    if index.exists():
        try:
            for item in json.loads(index.read_text(encoding="utf-8")).get("tasks") or []:
                if str(item.get("id")) == str(task_id):
                    return item.get("state") or "pending"
        except (OSError, json.JSONDecodeError):
            pass
    return "pending"


def _card_from_text(text, where):
    """从一张航卡文件里取出卡：Markdown（可带 `> 出处:` 行 + 一个 ```json 围栏）或纯 JSON。

    ⛔ 不做自由文本解析：卡必须是结构化的，人话放 `> 出处：`，机器读的那份放围栏里。
    """
    note = ""
    for line in text.splitlines():
        stripped = line.strip().lstrip(">").strip()
        for tag in ("出处", "来自"):
            if stripped.startswith(tag) and ("：" in stripped or ":" in stripped):
                note = stripped[len(tag):].lstrip("：: ").strip()
                break
        if note:
            break
    body = text
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.S)
    if fenced:
        body = fenced.group(1)
    try:
        card = json.loads(body)
    except json.JSONDecodeError:
        try:
            card = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("{}：读不出卡（要一份 JSON，或 ```json 围栏）—— {}".format(where, exc))
    if not isinstance(card, dict):
        raise ValueError("{}：卡必须是一个对象，不是 {}".format(where, type(card).__name__))
    return card, note


def intake(repo, paths, force=False, dry=False, no_chain=False):
    """收卡入库（1.30.9）：一张一个文件，校验通过才进 `.aurora/tasks/`。

    为什么要有这一层：卡以前只能整批 `init --file tasks.json`，因此「别的会话替我生成一张卡」
    要么手工改那个大 JSON，要么根本没路。这里把「交卡」变成一条命令，并把出处记进卡里。

    判据（⛔ 都是硬拒，不警告了事）：
      1. 字段校验（validate_task）——缺什么当场说。
      2. 预检可行性（preflight_refusals）——「ready 合取永远不可能成立」的卡不进库，
         ⛔ 不等到花完一轮模型钱才说这张卡本来就不行。
      3. id 撞了不覆盖：已存在的卡只有在 pending 且给了 --force 时才替。
    """
    ship_weights = None if dry else vessel_weights()
    with contextlib.nullcontext() if dry else _task_index_lock(repo):
        return _intake_task_index(repo, paths, force, dry, no_chain, ship_weights)


def _intake_task_index(repo, paths, force, dry, no_chain, ship_weights):
    store_file = repo / DEFAULT_STORE / "tasks.json"
    try:
        declarations = indexed_cards(store_file)
    except (OSError, json.JSONDecodeError) as exc:
        raise AuroraError("{} 读不出来：{}".format(store_file, exc),
                          fix="先修好 .aurora/tasks.json（或从备份恢复），⛔ 不要在半坏的索引上收卡")
    existing = dict(declarations)
    # 索引 ∪ 盘上（2026-11-27）：收卡时写回的是 `existing`，如果只从索引起手，
    # 索引里已经掉了的卡会被这次重写**再丢一次**（病灶见 `cards_on_disk` 记的那三张）。
    orphaned = 0
    for record in cards_on_disk(repo):
        if str(record["id"]) not in existing:
            existing[str(record["id"])] = record
            orphaned += 1
    if orphaned:
        print("索引少 {} 张，已按盘上补回（⛔ 不给理由就丢卡）".format(orphaned), file=sys.stderr)
    accepted, refused = [], []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = repo / path
        label = str(path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            refused.append((label, "读不出文件：{}".format(exc)))
            continue
        try:
            card, note = _card_from_text(text, label)
            validate_task(task_with_default_roles(card, repo))
            blocking, warnings = preflight_refusals(card, repo=repo)
            if blocking:
                refused.append((label, "；".join("{}：{}".format(item["code"], item["detail"])
                                                for item in blocking)))
                continue
        except ValueError as exc:
            refused.append((label, str(exc)))
            continue
        task_id = card["id"]
        prior = existing.get(task_id)
        if prior is not None:
            try:
                prior_state = state_of(repo, task_id)
            except Exception:
                prior_state = "unknown"
            if not force or prior_state != "pending":
                # 非 pending 一律走「已入港／supersede」同一套话术（2026-12-01，aurora-guard-p1）：
                # 以前只写「已在库」，读起来像「换个 id 就行」，于是有人直接去改已入港卡的卡面。
                # ⛔ `--force` 对非 pending 卡无效——这条分支就是它无效的证据，别在别处再放行。
                if prior_state != "pending":
                    refused.append((label, card_locked_message(task_id, prior_state)))
                else:
                    refused.append((label, "id「{}」已在库（state={}）；改 id，或对 pending 卡加 --force 重收"
                                    .format(task_id, prior_state)))
                continue
        try:
            source_file = str(path.relative_to(repo))
        except ValueError:
            source_file = label
        chain = []
        if not no_chain:
            chain, _root = chain_for(card)
            if chain:
                card["skills"] = chain
        if not dry:
            card["vessel"] = allocate_vessel(repo, card, weights=ship_weights)
        card["origin"] = {
            "file": source_file,
            "note": note,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "ingested_at": utc_now(),
        }
        accepted.append((task_id, card, len(warnings)))
        existing[task_id] = card

    if dry:
        for task_id, card, warned in accepted:
            print("DRY 收 {}  ← {}{}".format(
                task_id, card["origin"]["note"] or card["origin"]["file"],
                "" if not card.get("skills") else
                "（连锁 " + "、".join(item["name"] for item in card["skills"]) + "）"))
        for label, why in refused:
            print("DRY 拒 {}：{}".format(label, why))
        return 0 if not refused else 1

    for task_id, card, warned in accepted:
        save_task(repo, card, "pending", previous_declaration=declarations.get(task_id) if force else None)
        declarations[task_id] = card
        print("收 {}  ← {}{}".format(task_id, card["origin"]["note"] or card["origin"]["file"],
                                     "" if not warned else "（{} 条预检警告）".format(warned)))
        for item in card.get("skills") or []:
            print("   连锁 {}（{}）：{}".format(item["name"], item["relation"], item.get("why") or ""))
    if accepted:
        tasks = list(existing.values())
        store_file.parent.mkdir(parents=True, exist_ok=True)
        write_json(store_file, {"tasks": tasks})
    for label, why in refused:
        print("拒 {}：{}".format(label, why), file=sys.stderr)
    print("INTAKE 收 {} 张，拒 {} 张".format(len(accepted), len(refused)))
    return 0 if not refused else 1


def queue_tier(task):
    """排队档位（2026-12-01 教师令）：天明渡自改卡排在其他卡前面，0 档先走，1 档在后。

    为什么单给天明渡一档：这一层的卡改的是**发船装置本身**（航道判定、评审桥、宿主席、
    序列器）。装置带病时，后面所有卡都在带病跑——先修装置再开工，是唯一不返工的顺序。
    判据只看卡面声明的落点，⛔ 不看标题里的字：`allowed_paths`／`skills`／`fix_command`／
    `implement_command` 任一处指向 `skills/天明渡Aurora` 即为 0 档。
    """
    probes = []
    # 只看**卡的落点**（改哪里／挂哪件），⛔ 不看验靶命令：别的卡也会调 aurora.py 做闸，
    # 那说明它「用」装置，不说明它「改」装置——按命令判会把半个队列都抬成 0 档。
    for key in ("allowed_paths", "skills"):
        value = task.get(key)
        if isinstance(value, list):
            probes.extend(str(item) for item in value)
        elif value:
            probes.append(str(value))
    for text in probes:
        if "天明渡Aurora" in text:
            return 0
    return 1


def queue_order(tasks):
    """按档位排，再按 id——稳定键，同一批卡跑十次顺序一致（⛔ 不用时间戳）。"""
    return sorted(tasks, key=lambda item: (queue_tier(item), str(item.get("id") or "")))


def hold_cli(repo, scope=None, task_id=None, reason="", release=False, list_only=False,
             until_hours=None, as_json=False):
    """临时停航的记账口：设／解／列。⛔ 只改停航簿，⛔ 不动任何卡 state。"""
    body = read_hold(repo)
    if task_id and not scope:
        scope = "task:" + str(task_id)
    if list_only or (not scope and not release):
        rows = body.get("holds") or []
        if as_json:
            print(json.dumps({"holds": rows}, ensure_ascii=False))
            return 0
        if not rows:
            print("停航簿是空的：全队照常发船")
            return 0
        print("── 临时停航（{} 条）──".format(len(rows)))
        for item in rows:
            print("{}  {}  {}  {}".format(
                item.get("scope"), item.get("at") or "-", item.get("by") or "未记",
                item.get("reason") or ""))
        return 0
    if release:
        keep = [item for item in (body.get("holds") or [])
                if str(item.get("scope") or "") != str(scope)]
        dropped = len(body.get("holds") or []) - len(keep)
        body["holds"] = keep
        write_hold(repo, body)
        print("已解禁 {}：撤掉 {} 条".format(scope, dropped) if dropped
              else "没有这条停航：{}".format(scope))
        return 0
    if not reason.strip():
        raise AuroraError("停航必须写理由", fix='加 --reason "为什么停、等什么再开"')
    entry = {"scope": str(scope), "reason": str(reason).strip(), "by": "宿主（人 / 主 agent）",
             "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if until_hours:
        entry["until"] = time.time() + float(until_hours) * 3600
        entry["until_human"] = time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                            time.localtime(entry["until"]))
    body["holds"] = [item for item in (body.get("holds") or [])
                     if str(item.get("scope") or "") != str(scope)] + [entry]
    path = write_hold(repo, body)
    print("已停航 {}：{}（簿：{}）".format(scope, entry["reason"], path))
    return 0


def preflight_batch(repo, ids=None, chain_mode=None):
    """批次预检（1.30.9）：发船前把「这一批能不能一起发」一次问清。

    ⛔ 只读：不改 state、不写回卡、不发船。判据全部复用现成的（单卡 ready 合取、船员形状、
    撞坞聚簇），本件不新造一条裁决。
    """
    tasks = load_all_cards(repo)
    unknown_ids = []
    if ids:
        wanted = set(ids)
        tasks = [item for item in tasks if item.get("id") in wanted]
        unknown_ids = sorted(wanted.difference(item["id"] for item in tasks))
    # 索引少卡要说出来（2026-11-27）：静默少张卡＝静默少发一趟船。
    index_ids = set()
    index_path = Path(repo) / DEFAULT_STORE / "tasks.json"
    if index_path.exists():
        try:
            index_ids = {str(item.get("id")) for item in
                         (read_json(index_path).get("tasks") or []) if item.get("id")}
        except (OSError, ValueError):
            index_ids = set()
    disk_ids = {str(item.get("id")) for item in cards_on_disk(repo)}
    drift = sorted(disk_ids - index_ids) if index_ids else []
    if drift:
        print("⚠️ 索引少 {} 张（盘上有定义，按盘上补）：{}".format(len(drift), "、".join(drift)),
              file=sys.stderr)
    pending = queue_order([item for item in tasks if state_of(repo, item["id"]) == "pending"])
    _root = skills_root_now()
    _mode = chain_mode or chain_mode_now()
    lines = ["── 航卡预检 · 发船前（只读：不改状态、不发船）──"]
    for task_id in unknown_ids:
        lines.append("卡 {}  拒  task_not_found：任务索引和磁盘记录里都没有这张卡".format(task_id))
    blocked_total = len(unknown_ids)
    crew_base = crew.load(repo)
    for task in pending:
        blocking, warnings = preflight_refusals(task, repo=repo)
        merged, overridden, _ = crew.merge_card_crew(crew_base, task)
        missing = crew.missing_roles(merged)
        probe = crew.probe(merged, deep=False) if merged else {"roles": {}}
        dead = [role for role, info in (probe.get("roles") or {}).items()
                if not info.get("ok") and info.get("command")]
        cost = ceiling_of(task) if "ceiling_of" in globals() else task.get("cost_ceiling")
        chain = task.get("skills") or []
        # 卡上没有连锁时，这里算一份**建议**（⛔ 不写卡、⛔ 不进裁决），
        # 让人在发船前看见「它本来会挂哪几件」。`--skills-mode off` 就不算。
        suggested = [] if (chain or _mode == "off") else chain_for(task, mode=_mode, root=_root)[0]
        seats = "全局" if not overridden else "卡上覆盖 " + "、".join(overridden)
        verdict = "可发" if not blocking else "拒"
        lines.append("卡 {}  {}  船员 {}  成本上限 {}  完工 {}".format(
            task["id"], verdict, seats, cost, task.get("state") or "pending"))
        for item in blocking:
            blocked_total += 1
            lines.append("   ✗ {}：{}".format(item["code"], item["detail"]))
        for item in warnings:
            lines.append("   ! {}".format(item["code"]))
        if missing:
            lines.append("   ✗ 缺角色：{}（发船会在船员闸被拦）".format("、".join(missing)))
            blocked_total += 1
        if dead:
            lines.append("   ✗ 探不通：{}（只查可执行文件；模型落档由发船时深探）".format("、".join(dead)))
            blocked_total += 1
        if chain:
            # 连锁只是建议位：⛔ 不进 ready 合取，所以这里印的是「它会读到什么」，不是裁决。
            lines.append("   连锁 " + "、".join(
                "{}（{}）".format(item["name"], item["relation"]) for item in chain))
            for item in chain + suggested:
                if item.get("relation") != "touches":
                    continue
                skill_dir = Path(item["path"])
                if not skill_dir.is_absolute():
                    # 清单／索引里的 path 是相对技能库根（`skills/来雪亭Lesciotia`）；
                    # 也容忍只写目录名（`来雪亭Lesciotia`）的那种。
                    skill_dir = (_root.parent / skill_dir
                                 if (_root.parent / skill_dir).exists() else _root / skill_dir)
                gates = skillchain.gates_of(skill_dir)
                if gates:
                    lines.append("      交船前该跑的自家闸：{} —— ⛔ 本件不代跑".format("、".join(gates)))
        if suggested:
            lines.append("   连锁（建议，卡上没有）：" + "、".join(
                "{}（{}）".format(item["name"], item["relation"]) for item in suggested))
    if pending:
        total_cost = sum(float(item.get("cost_ceiling") or 0) for item in pending)
        _aur = [item for item in pending if queue_tier(item) == 0]
        if _aur:
            lines.append("排队档位：天明渡相关 {} 张先走（{}），其余 {} 张按 id".format(
                len(_aur), "、".join(item["id"] for item in _aur), len(pending) - len(_aur)))
        lines.append("批次 {} 张待发，成本上限之和 {}".format(len(pending), total_cost))
        try:
            sys.path.insert(0, str(SKILL_ROOT / "scripts"))
            import aurora_parallel as _par
            clusters = _par.berth_clusters(pending)
        except Exception as exc:  # 扫不了要出声，⛔ 不许当「没冲突」
            lines.append("同坞  这轮没扫：{}（⛔ 没扫 ≠ 没冲突）".format(exc))
        else:
            for cluster in clusters.get("clusters") or []:
                lines.append("同坞  {} 被 {} 张卡声明：{}（自动串行组 {}）".format(
                    cluster["berth"], len(cluster["cards"]), "、".join(cluster["cards"]),
                    cluster["group"]))
                for group in cluster["merges"]:
                    lines.append("      疑似同一件事：{} —— 要并卡跑 `aurora merge`（本件不并）"
                                 .format("、".join(group)))
            lines.append("同坞  {} 对撞坞，聚成 {} 处".format(
                clusters.get("pairs", 0), len(clusters.get("clusters") or [])))
            # 船坞容量与批次（1.30.14）：把「这一批能不能一起发」从算力问题拉回机器现状。
            # ⛔ 只出建议：不改批次、不改 state、不发船；读数读不出就按保守档并明说。
            try:
                sys.path.insert(0, str(SKILL_ROOT / "scripts"))
                import aurora_capacity as _cap
            except Exception as exc:
                lines.append("容量  这轮没算：{}（⛔ 没算 ≠ 够用）".format(exc))
            else:
                facts = _cap.probe(repo)
                lanes, reasons = _cap.lanes_of(facts, pending)
                scheme = _cap.plan(repo, pending, lanes, clusters=clusters,
                                   disk_free_mb=facts.get("disk_free_mb"))
                lines.append("")
                lines.extend(_cap.render(facts, scheme, lanes, reasons))
    elif tasks or not unknown_ids:
        lines.append("没有 pending 的卡：没什么可发的")
    lines.append("结论 " + ("PASS" if blocked_total == 0 else "REFUSED（{} 条硬伤）".format(blocked_total)))
    print("\n".join(lines))
    return EXIT_PREFLIGHT if blocked_total else 0


def dry_run(repo):
    _, tasks = load_tasks(repo)
    print(f"Tasks: {len(tasks)}")
    for task in tasks:
        state = task['state'] if 'state' in task else 'pending'
        print(f"- {task['id']}: {state}")
        if task.get("goal") and not task.get("goal_check"):
            print(f"  ⚠️ {task['id']}: 声明了 goal 但没有 goal_check ⇒ run 会停在 missing_check（缺证据不补判）")
        elif not task.get("goal"):
            print(f"  · {task['id']}: 未声明 goal（旧卡兼容路径，只按 build/test/review 判）")
        if task.get("model_group"):
            print(f"  · {task['id']}: model_group={task['model_group']}（只经 $AURORA_MODEL_GROUP 传给命令）")
        blocking, warnings = preflight_refusals(task, repo=repo)
        for item in blocking:
            print(f"  ⛔ {task['id']}: 前置预检会拒（{item['code']}）——run 不建 worktree、不跑实现器")
        for item in warnings:
            print(f"  ⚠️ {task['id']}: {item['code']}（{item['detail']}）")
    return 0


# 交接批（2026-11-24 加）：这条来自一段外部判读（BV1BJyDzqEdX，Hermes 迁移之所以难）。
# 它的立论是「该成长的是你的自动化系统，不是某个 agent」——四件套里第三件正好是任务状态：
# 换一个 agent／换一台机器，先读任务状态就能接着干。本件能保证的是「状态本身可搬」，
# 所以这里补三件只读、只显示、绝不改裁决的东西：可移植性审计、同组活卡、陈旧卡。

ACTIVE_STATES = {"planning", "implementing", "testing", "fixing", "reviewing"}
# 可移植性审计时豁免的键：这些字段是**机器本地状态**，天生是绝对路径（worktree 就在本机盘上）。
PORTABLE_EXEMPT_KEYS = {"worktree", "worktree_path", "repo"}
# 明确包裹的网址可包含中文标点；裸网址后可能直接接「，本机副本=/目录/文件」。
WEB_URL_RE = re.compile(r"""https?://(?:[^\s<>"'`()]|\([^\s<>"'`()]*\))+""", re.IGNORECASE)
WEB_LINK_RE = re.compile(r"<https?://[^<>\s]+>|\]\(" + WEB_URL_RE.pattern + r"(?=[\s)])", re.IGNORECASE)
# 中文标点也可出现在网址本身，仅在其后另起本机路径或「标签=本机路径」时断开。
PROSE_BREAK_RE = re.compile(r"\]\(|[，。；、！？：](?=(?:[\w.-]+[=:：])?(?:/|~/|[A-Za-z]:[\\/]))")
ABS_PATH_RE = re.compile(r"""(?:^|[\s"'`=:(])(?:~/|[A-Za-z]:[\\/]|/[^\s"']+/)""")


def _walk_strings(obj, key=None, task_id=None, *, index=False):
    """遍历审计字段，索引顶层的 tasks 列表按卡标记来源。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, k, task_id, index=index and k == "tasks" and isinstance(v, list))
    elif isinstance(obj, list):
        for item in obj:
            owner = task_id
            if index and isinstance(item, dict) and isinstance(item.get("id"), str):
                owner = item["id"] or None
            yield from _walk_strings(item, key, owner)
    elif isinstance(obj, str):
        yield task_id, key, obj


def portability_audit(repo, tasks=None):
    """查「这张卡集能不能跟着仓库一起搬走」。

    判据只有一条：卡（`.aurora/tasks.json` 与 `.aurora/tasks/<id>/task.json`）里除本地状态字段外，
    ⛔ 不许出现绝对路径。因为绝对路径一写进卡，换机器／换目录就得手工改卡——
    这正是「换 agent 才发现迁不过去」的第一步。
    ⚠️ 这是审计，不是门禁：`run` 不会因为它拒跑（老仓库里带绝对路径的旧卡照常能用）。
    """
    findings = []
    seen = set()
    store = repo / DEFAULT_STORE
    card_files = []
    if (store / "tasks.json").exists():
        card_files.append(store / "tasks.json")
    tasks_root = store / "tasks"
    if tasks_root.exists():
        card_files.extend(sorted(p for p in tasks_root.glob("*/task.json")))
    for path in card_files:
        is_index = path == store / "tasks.json"
        leaf_id = None if is_index else path.parent.name
        try:
            data = read_json(path)
        except (json.JSONDecodeError, OSError):
            findings.append({"file": str(path.relative_to(repo)), "field": None, "task_id": leaf_id,
                             "value": "<无法解析>", "why": "文件读不出来，搬走也带不动"})
            continue
        for task_id, key, value in _walk_strings(data, task_id=leaf_id, index=is_index):
            if key in PORTABLE_EXEMPT_KEYS:
                continue
            # 相邻 Markdown 链接的 ]( 也会引入一个独立目标，即使它前面没有空格。
            prose = WEB_LINK_RE.sub(" ", value)
            if any(ABS_PATH_RE.search(WEB_URL_RE.sub(" ", part)) for part in PROSE_BREAK_RE.split(prose)):
                # 卡集与叶卡是同一卡的两份记录，不同卡要各自指出。
                location = (task_id, key, value)
                if location in seen:
                    continue
                seen.add(location)
                findings.append({"file": str(path.relative_to(repo)), "field": key, "task_id": task_id,
                                 "value": value, "why": "绝对路径：换目录／换机器后失效"})
    return findings


def store_size(repo, _memo=None):
    """`.aurora` 占多大（字节）——顺手给一个「盘别被它写满」的读数。

    性能（aurora-perf-p1，2026-12-01）：一次 `status` 里这个函数会被调两次
    （打占用行 + 判 2 GB 阈值），每次都是一趟全树 `rglob`——本机实测 12 194 个文件、
    53 080 次 `posix.stat`，占 `status` 的 90%。

    ⛔ 不引入跨进程缓存（那是第二个真值源，forbidden 第 8 条）：去重只活在
    **一次调用**的内存里，进程一退就没了，所以「漏」的时间窗是零。
    传 `_memo`（一个 dict）就在该 dict 里记一次；不传就是老行为，一趟一扫。
    """
    key = str(repo)
    if _memo is not None and key in _memo:
        return _memo[key]
    root = repo / DEFAULT_STORE
    total = 0
    if root.exists():
        for path in root.rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
    if _memo is not None:
        _memo[key] = total
    return total


def human_size(num):
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.1f}{unit}" if unit != "B" else f"{int(num)}B"
        num /= 1024
    return f"{num:.1f}GB"


def age_days(stamp):
    """`utc_now()` 的字符串 → 距今多少天（浮点，坏值返回 None）。⛔ 按 UTC 算，不借本机时区。"""
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - when).total_seconds() / 86400.0


# ── 船名与航次号（显示层，⛔ 不碰 task_id／账本／worktree 分支）──────────────────
# 去 I/O 的 24 字母表：A=0点 … H=7点, J=8点 … N=13点, P=14点 … Z=23点。
# 去掉 I、O 是为了终端里不跟 1、0 看花眼；正好剩 24 个，跟小时一一对应。
_VOYAGE_HOURS = "ABCDEFGHJKLMNPQRSTUVWXYZ"


_VESSEL_MAX = 14  # 短船名上限（不含「号」）：超过就缩略，短名原样用。

# 默认短名备选（彩蛋）：十六铺／温州沿海真实老船名 ＋ 用户追加的雅名。
# 分配概率（用户令 2026-11-30 改）：身份／东十四／其余各 = 14:7:1（票额比），
# 总票 140+70+83×10=1040 ⇒ 归一后身份≈13.46%、东十四≈6.73%、每条普通≈0.96%。
# 2026-11-30 追加 24 条温州沿海地名与神祇名（南麂…天光晓），与其余普通船同权。
# 新卡用持久加权洗牌袋；旧显示回退仍用 hostname 确定性掷骰（比例同步）。
# 已写入 task.vessel 的卡不再重抽，⛔ 不会因换算法改变历史航次。
_VESSEL_SHARE_UNIT = 10           # 「1 份」的票额：身份 14 份、东十四 7 份、普通各 1 份
_VESSEL_ID_SHARE = 14 / 104          # 身份在总空间：14 份 ≈13.46%（与权重 140/1040 一致）
_VESSEL_DONGSHI_SHARE = 7 / 104      # 东十四在总空间：7 份 ≈6.73%（权重 70/1040）
_VESSEL_DONGSHI_IN_EGG = 7 / 90      # 身份之外（彩蛋空间）：东十四 7/(83+7)=7/90≈7.78%
_VESSEL_EGGS = (
    "东十四", "民主", "民主4", "民主18", "民主19", "工农兵10", "工农兵19",
    "太平", "广济", "百灵", "喜鹊", "新上海", "温州", "永宁", "繁新", "荣新",
    "昌新", "盛新", "展新", "望新", "茂新", "鸿新", "长自", "长力", "长松",
    "长柏", "长更", "长生", "长锦", "长绣", "长山", "长河", "海晏", "康克斯特",
    "穿山", "大华", "海平",
    # 2026-11-28 追加的雅名（与普通船同权）
    "蜜柑", "禅院", "教院", "茶院", "中川", "磁石", "流形", "欧式", "丰多",
    "翡冷翠", "普拉托", "华盖", "墨池", "七虹桥", "谢池", "安澜", "来雪",
    "照月", "太玉", "鸡尾酒", "水滴", "乌塞拉", "蝶花",
    # 2026-11-30 追加：温州沿海地名与神祇名（与普通船同权，各 1 份）
    "南麂", "北麂", "蓝色空间", "王希天", "高昌", "楼兰", "于阗", "葱岭",
    "东瓯王", "杨府", "平水", "三港", "忠靖", "临水夫人", "马夫人", "天后",
    "日头佛", "月光佛", "响佛", "闪龙", "蓝冲", "横河", "龙星", "天光晓",
)


def _vessel_roll():
    """本机 hostname → [0,1) 确定性概率值。⛔ 不读时钟、不用随机数。"""
    host = ""
    try:
        host = socket.gethostname() or ""
    except OSError:
        pass
    digest = int(hashlib.sha256(("vessel-egg|" + host).encode("utf-8")).hexdigest()[:8], 16)
    return digest / 0xFFFFFFFF


def _default_vessel_egg(p=None):
    """按概率选一条彩蛋船名：东十四 7/90（彩蛋空间内），其余 83 条均分余下（各 1/90）。

    p 是 [0,1) 的本机概率值；调用方若已掷过就传进来，避免重复 hash。
    比例随 _VESSEL_DONGSHI_SHARE／_VESSEL_EGGS 走，⛔ 不在这里写死数字。
    """
    q = _vessel_roll() if p is None else p
    if q < _VESSEL_DONGSHI_IN_EGG:
        return "东十四"
    others = _VESSEL_EGGS[1:]        # 83 条（池里第一条就是东十四）
    idx = int((q - _VESSEL_DONGSHI_IN_EGG) / (1 - _VESSEL_DONGSHI_IN_EGG) * len(others))
    return others[min(idx, len(others) - 1)]


_VESSEL_IDENTITY_CACHE = {}


def _vessel_identity():
    """身份名（未做概率选择）：AURORA_VESSEL > git user.name > USER；取不到返回空。

    结果按环境变量缓存：GUI 每 1.8s 轮询一次，⛔ 不为一个显示名反复起 git 子进程。
    """
    cache_key = ((os.environ.get("AURORA_VESSEL") or "").strip(),
                 os.environ.get("USER") or os.environ.get("USERNAME") or "")
    if cache_key in _VESSEL_IDENTITY_CACHE:
        return _VESSEL_IDENTITY_CACHE[cache_key]
    raw = ""
    env = (os.environ.get("AURORA_VESSEL") or "").strip()
    if env:
        raw = env
    if not raw:
        try:
            p = subprocess.run(["git", "config", "user.name"], capture_output=True,
                               text=True, timeout=3)
            raw = (p.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            raw = ""
    if not raw:
        raw = (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip()
    if not raw or raw.lower() in {"root", "none", "unknown"}:
        _VESSEL_IDENTITY_CACHE[cache_key] = ""
        return ""
    resolved = raw[:-1] if raw.endswith("号") else raw
    _VESSEL_IDENTITY_CACHE[cache_key] = resolved
    return resolved


def _vessel_raw():
    """最终船名核心（不含「号」）：33.33% 用身份名，66.67% 走彩蛋池。

    AURORA_VESSEL 显式指定时是硬覆盖，永远用它（调试／用户主动认领船名）。
    其余情况按 hostname 确定性掷骰：落在身份份额用身份名，否则走彩蛋池。
    ⛔ 同一台机器反复 status 结果一致。
    """
    env = (os.environ.get("AURORA_VESSEL") or "").strip()
    if env:                            # 显式认领：硬覆盖，不走概率
        return env[:-1] if env.endswith("号") else env
    p = _vessel_roll()
    if p < _VESSEL_ID_SHARE:
        identity = _vessel_identity()  # 只在需要时才跑 git，省一次子进程
        if identity:
            return identity
    # 彩蛋份额：把 p 从 [ID_SHARE,1) 归一化到 [0,1) 再按 14/86 分
    q = (p - _VESSEL_ID_SHARE) / (1 - _VESSEL_ID_SHARE)
    return _default_vessel_egg(q)


def _vessel_short(raw):
    """身份源 → 短核心名（不含「号」）：短名原样，长 ID 缩成可辨识短名。

    长 ID 的常见形态逐个拆：邮箱取 local part；GitHub noreply 的数字前缀去掉；
    仍过长的在自然断点取前段，实在没断点就截前 12 位 + 2 位确定性校验（防歧义）。
    ⛔ 不掷骰、不读时钟：同一身份每次缩略结果必须一致。
    """
    s = (raw or "").strip()
    if "@" in s:                       # 邮箱：336877330+L4ST-afk@users.noreply.github.com
        s = s.split("@", 1)[0]
    s = re.sub(r"^\d+[+._-]", "", s).strip("+._-")  # 去 GitHub noreply 的数字前缀
    if not s:
        s = _default_vessel_egg()
    if len(s) <= _VESSEL_MAX:
        return s
    parts = re.split(r"[+._]", s)      # 自然断点优先，⛔ 不从连字符中间砍（dia-shadow 是完整词）
    head = parts[0] if len(parts[0]) >= 3 else s
    if len(head) > _VESSEL_MAX:
        tail = hashlib.sha256(s.encode("utf-8")).hexdigest()[:2]
        head = head[:12] + tail
    return head


def vessel_name():
    """执航船舶名（显示层短名，统一带「号」）：Zane号／dia-shadow号。

    纯显示层，一个用户一艘船；⛔ 不当主键。短名原样，长 ID 经 _vessel_short 缩略；
    中文环境下裸名看着像用户本人就是那条船，故一律带「号」。完整身份见 vessel_full_name。
    """
    # 2026-11-28 用户令：「执航的'{船名}'和'号'中间给一个空格」。
    # 拉丁船名与「号」之间补一个空格（dia-shadow 号），中西文混排不贴字；
    # 已是中文船名（如「北辰」）也统一补，保持同一写法。
    return _vessel_short(_vessel_raw()) + " 号"


def vessel_full_name():
    """完整船名（未缩略，带「号」）：给 title 核对用，确认短名对应谁。"""
    return _vessel_raw() + "号"


def vessel_pool():
    """真实船名去重池（显示层短名，含「 号」），供建卡与翻页共用。

    2026-11-28 修：旧版用 `_vessel_raw()`（**掷骰结果**）当池首项，而掷骰落在彩蛋上时
    身份名根本不进池——于是 `vessel_weights` 给身份留的 140 票无处安放，
    `assert sum(...) == 2880` 当场炸。
    判据：池是**候选全集**，不是「本机这次抽到的那一条」；身份名只要存在就必须在池里，
    ⛔ 不因本机这次没抽到它就把它从候选里删掉（那会让权重表与池对不上）。
    """
    out = []
    identity = _vessel_identity()
    if identity:
        out.append(_vessel_short(identity) + " 号")
    for name in _VESSEL_EGGS:
        label = _vessel_short(name) + " 号"
        if label not in out:
            out.append(label)
    return out


def vessel_weights():
    """船号的精确整数票份额：身份 140／东十四 70／其余各 10，共 1040。

    票额比 14:7:1（用户令 2026-11-30）；池 = 身份 1 条 ＋ 彩蛋 84 条 = 85 条，
    彩蛋里东十四 70 票、其余 83 条各 10 票 ⇒ 140 + 70 + 83×10 = 1040。
    归一概率：身份 140/1040≈13.46%、东十四 70/1040≈6.73%、其余各 10/1040≈0.96%。
    ⛔ 不写死总数：池大小会随彩蛋增减变，总数必须由池现算，加一条船名就断言炸。
    身份缺失时把 140 票按原比例分给彩蛋池，⛔ 不把缺失身份变成零概率空项。
    """
    pool = vessel_pool()
    identity = _vessel_identity()
    identity_label = (_vessel_short(identity) + " 号") if identity else None
    weights = {}
    for name in pool:
        if identity_label and name == identity_label:
            weights[name] = 14 * _VESSEL_SHARE_UNIT
        elif name == "东十四 号":
            weights[name] = 7 * _VESSEL_SHARE_UNIT
        else:
            weights[name] = _VESSEL_SHARE_UNIT
    if not identity_label:
        # 无身份时仍保留东十四 7 份；其余船均分余下票数。
        others = [name for name in pool if name != "东十四 号"]
        base, extra = divmod(14 * _VESSEL_SHARE_UNIT + 7 * _VESSEL_SHARE_UNIT
                             + _VESSEL_SHARE_UNIT * (len(pool) - 2), len(others))
        for index, name in enumerate(others):
            weights[name] = base + (1 if index < extra else 0)
    # 总数由池现算：身份 140 + 东十四 70 + 其余各 10。
    expected = (14 * _VESSEL_SHARE_UNIT + 7 * _VESSEL_SHARE_UNIT
                + _VESSEL_SHARE_UNIT * (len(pool) - 2)) if identity_label else sum(weights.values())
    assert sum(weights.values()) == expected, (
        "vessel weights must sum to %d, got %d" % (expected, sum(weights.values())))
    return weights


VESSEL_SHUFFLE_FILE = "vessel-shuffle.json"


def _shuffle_bag(pool, last=None, weights=None, rng=None):
    """加权洗牌袋：每轮精确兑现票额，且相邻（含跨轮）不重复。

    每次按剩余票额抽候选，但先检查「抽完后剩余序列仍可无相邻重名」。
    这样不会走到末尾只剩同一种船而死循环；均匀池仍等价于 Fisher–Yates。
    """
    import random
    rng = rng or random.SystemRandom()
    left = {name: int((weights or {}).get(name, 1)) for name in pool}
    if any(count <= 0 for count in left.values()):
        raise ValueError("shuffle weights must be positive integers")
    total = sum(left.values())
    previous = last if last in left else None
    bag = []
    while total:
        feasible = []
        for name, count in left.items():
            if not count or name == previous:
                continue
            left[name] -= 1
            remaining = total - 1
            if remaining:
                max_name, max_count = max(left.items(), key=lambda item: item[1])
                limit = remaining // 2 if max_name == name else (remaining + 1) // 2
                valid = max_count <= limit
            else:
                valid = True
            left[name] += 1
            if valid:
                feasible.append((name, count))
        if not feasible:
            raise ValueError("weighted bag has no non-repeating arrangement")
        pick = rng.randrange(sum(count for _, count in feasible))
        for name, count in feasible:
            if pick < count:
                break
            pick -= count
        bag.append(name)
        left[name] -= 1
        total -= 1
        previous = name
    return bag


def allocate_vessel(repo, task, *, weights=None):
    """新卡建卡时从持久洗牌袋抽一条真实船名，写进 task.vessel。

    状态在 `.aurora/vessel-shuffle.json`，跨命令、跨重启连续；每轮精确兑现权重票额。
    显式 AURORA_VESSEL 是用户指定身份，不覆盖；已有 vessel 的旧卡也不重抽。
    """
    if task.get("vessel") or os.environ.get("AURORA_VESSEL", "").strip():
        return task.get("vessel") or vessel_name()
    if weights is None:
        weights = vessel_weights()
    pool = list(weights)
    if not pool:
        raise AuroraError("真实船号池为空", fix="检查 _VESSEL_EGGS 与 AURORA_VESSEL")
    store = Path(repo) / DEFAULT_STORE
    store.mkdir(parents=True, exist_ok=True)
    handle = filelock.open_locked(store / "vessel-shuffle.lock", blocking=True)
    try:
        path = store / VESSEL_SHUFFLE_FILE
        try:
            state = read_json(path)
        except (OSError, ValueError):
            state = {}
        signature = json.dumps(weights, ensure_ascii=False, sort_keys=True)
        # 权重或船池变更时作废旧袋，⛔ 不拿旧概率继续分新卡。
        same_pool = state.get("weights") == signature
        bag = [x for x in (state.get("bag") or []) if x in pool] if same_pool else []
        last = state.get("last") if same_pool else None
        if not bag:
            bag = _shuffle_bag(pool, last=last, weights=weights)
        chosen = bag.pop(0)
        write_json(path, {"version": 2, "weights": signature, "bag": bag, "last": chosen})
        return chosen
    finally:
        filelock.release(handle)


def _voyage_prefix(dt):
    """航次码前缀：年末位 + 月 + 日 + 小时字母（如 61128V）。"""
    return "{}{:02d}{:02d}{}".format(
        dt.year % 10, dt.month, dt.day, _VOYAGE_HOURS[dt.hour])


def _voyage_seq(idx):
    """同小时序号：A→B→…→Z→AA→AB…（超过 26 进位成两位，防批量建卡撞号）。"""
    if idx < 26:
        return chr(ord("A") + idx)
    return chr(ord("A") + idx // 26 - 1) + chr(ord("A") + idx % 26)


# 航次码形状：5 位数字（年末位／月／日）＋ 小时字母 ＋ 1–2 位序号字母。
_VOYAGE_CODE_RE = re.compile(r"^(\d)(\d{2})(\d{2})([A-Z])([A-Z]{1,2})$")


def voyage_code_format_ok(code):
    """航次码形状对不对（`codes` 用它判「格式异常」）。⛔ 不判唯一性，那是另一件事。"""
    match = _VOYAGE_CODE_RE.match(str(code or "").strip())
    if not match:
        return False
    _year, month, day, hour, _seq = match.groups()
    if not 1 <= int(month) <= 12 or not 1 <= int(day) <= 31:
        return False
    return hour in _VOYAGE_HOURS


def voyage_code_prefix_of(code):
    """从一枚合法航次码里取出「同小时桶」前缀（5 位数字 ＋ 小时字母）。"""
    match = _VOYAGE_CODE_RE.match(str(code or "").strip())
    if not match:
        return None
    year, month, day, hour, _seq = match.groups()
    return year + month + day + hour


def voyage_taken_codes(directory, skip=None):
    """全库（同级 tasks 目录）已 pin 的航次码 → {code: task_id}。

    2026-12-01 加（aurora-guard-p1）。病灶：旧 `voyage_code()` 定序号只看「同小时兄弟卡
    的建卡时间排序」，**不查已被 pin 的码**——`mutual-learning-operations-p1` 与
    `mutual-learning-visual-p1` 于是都拿到 61128VF，`status` 照常显示，没人报错。
    现在把「已经发出去的号」当成占用表，新号必须绕开它。⛔ 只读，不改任何卡。
    """
    taken = {}
    parent = Path(directory).parent
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return taken
    for entry in entries:
        if not entry.is_dir() or (skip and entry.name in skip):
            continue
        record_path = entry / "task.json"
        if not record_path.exists():
            continue
        try:
            record = read_json(record_path)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        code = str(record.get("voyage_code") or "").strip()
        if code:
            taken.setdefault(code, str(record.get("id") or entry.name))
    return taken


def _voyage_base_index(directory, dt):
    """同小时兄弟卡按建卡时间排序，本卡排第几位（老口径，只作**起点**，不是结论）。"""
    siblings = []
    parent = Path(directory).parent
    try:
        for d in parent.iterdir():
            if not d.is_dir() or not (d / "task.json").exists():
                continue
            try:
                s = (d / "task.json").stat()
                b = getattr(s, "st_birthtime", s.st_mtime)
                bdt = datetime.fromtimestamp(b)
            except OSError:
                continue
            if (bdt.year, bdt.month, bdt.day, bdt.hour) == (dt.year, dt.month, dt.day, dt.hour):
                siblings.append((b, d.name))
    except OSError:
        return 0
    siblings.sort()
    return next((i for i, (_, name) in enumerate(siblings) if name == Path(directory).name), 0)


def voyage_code(directory, taken=None):
    """航次号：年末位+月日+小时字母+序号字母，如 61126XA。

    首次建卡按 task.json 的 st_birthtime 计算并持久化；之后只读 voyage_code，
    避免文件重写刷新 birthtime 后漂移。取不到建卡时间且尚未固定时返回 None。

    **pin 前必查全库**（2026-12-01，aurora-guard-p1）：基准序号只是起点；若
    `前缀+序号` 已被别的卡 pin 走，就在**同一小时桶内顺延**（A→B→…→Z→AA），
    ⛔ 不再出现两张卡同号而没人报错。用户手给的 `voyage_code` 视为权威，原样返回、
    ⛔ 不改写（要改由人显式改，或对 pending 卡跑 `codes --fix`）。

    `taken` 可传入调用方**已经扫好**的占用表（`codes` 逐卡循环时避免 O(n²) 重扫）。
    """
    path = Path(directory) / "task.json"
    try:
        record = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        record = {}
    pinned = str(record.get("voyage_code") or "").strip()
    if pinned:
        return pinned
    try:
        st = path.stat()
        born = getattr(st, "st_birthtime", None)
        if born is None:
            born = st.st_mtime
        dt = datetime.fromtimestamp(born)
    except OSError:
        return None
    prefix = _voyage_prefix(dt)
    if taken is None:
        taken = voyage_taken_codes(directory)
    idx = _voyage_base_index(directory, dt)
    code = prefix + _voyage_seq(idx)
    # 顺延上限：同小时桶最多 26×27 个号；撞满就是异常，⛔ 不无限循环。
    for _ in range(26 * 27):
        if code not in taken:
            return code
        idx += 1
        code = prefix + _voyage_seq(idx)
    return code

def task_label(directory, task_id=None, code=None):
    """人读船卡标签：航次只作显示前缀，task_id 仍是唯一主键。

    `code` 可传入调用方**已经读到**的 `voyage_code`（aurora-perf-p1，2026-12-01）：
    `status` 逐卡循环里 `record` 已经是一份 `task.json`，再让本函数去 `read_json`
    同一份文件就是白读一遍（本机实测 40 张卡 × 1 次重复读）。
    不传就是老行为，自己去读。
    """
    if code is None:
        code = voyage_code(directory)
    ident = str(task_id) if task_id is not None else Path(directory).name
    return "【航次】{} {}".format(code, ident) if code else ident


def group_peers(repo, task, probe_lock=False):
    """同 `resource_group` 的**别的卡**里，谁是活的（在跑 / 卡着等人）。

    视频里那条「先查有没有同类任务，有就认领」在本件只做一半：本件不认领（那是调度器的事），
    只回答「这组现在有人吗」。`probe_lock=True` 时额外探 `.lock`（跨进程才看得出真在跑），
    只在 `run` 里用——`status` 是只读的，⛔ 不去创建锁文件。
    """
    group = task.get("resource_group")
    if not group:
        return []
    peers = []
    tasks_root = repo / DEFAULT_STORE / "tasks"
    if not tasks_root.exists():
        return peers
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists() or directory.name == task.get("id"):
            continue
        try:
            record = read_json(record_path)
        except (json.JSONDecodeError, OSError):
            continue
        if record.get("resource_group") != group:
            continue
        state = record.get("state", "pending")
        live = state in ACTIVE_STATES
        if probe_lock and not live:
            try:
                handle = filelock.open_locked(directory / ".lock", blocking=False)
                filelock.release(handle)   # 能拿到＝没人跑
            except filelock.LockBusy:
                live = True               # 拿不到＝另一个进程正持有
        peers.append({"id": record.get("id") or directory.name, "state": state, "live": live})
    return peers


# ── 航海语气（1.13.0 加，趣味层）──────────────────────────────────────────
# 借温州→上海这条真实航线的形态去讲进度，⛔ 不替换事实：状态名、数字、下一步命令
# 一律原样单独成行，语气块只是加在摘要下面的一块「航海日志」，`--voice plain` 可关。
# 每个说法都对应真实环节：瓯江口拦门沙要候潮、台州湾与舟山渔场是渔网与渔船密集区（雷达与瞭望都要用上）、
# 杭州湾潮差大流向急（可达 5–6 m）、长江口是浑水与咸淡水交界、吴淞口要引航员登轮；
# 纬度从 28.0°N 走到 31.2°N 就是航程本身，⛔ 不虚构里程与时间。
NAUTICAL_STATE = {
    "pending": ("瓯江口外，等潮水", 28.0, "潮到了就发船。Aye, aye, Captain"),
    "planning": ("过拦门沙，抬脚出港", 28.2, "这段最浅，跟着标走"),
    "implementing": ("洞头洋到台州湾，主机全速", 28.6, "Steady as she goes"),
    "fixing": ("回舵，重测一遍再进", 29.0, "Aye。浅滩不是终点，是读数"),
    "testing": ("台州湾外，过测深线", 29.3, "读数说话，不看水色"),
    "reviewing": ("舟山渔场，瞭望员报灯", 30.0, "左红右绿，别抢渔船的道"),
    "ready_to_commit": ("吴淞口外，等引航员", 31.0, "引航员不点头，船不进黄浦江"),
    "committed": ("靠泊上海港", 31.2, "缆已上车。All hands，收工"),
    "cancelled": ("掉头回温州", 28.0, "这趟作废，风还是那阵风"),
    "stuck": ("航道中途，抛锚待援", 29.5, "先抛锚，再测深。别硬顶"),
}
NAUTICAL_HAZARD = {
    "preflight_refused": "出港文书没齐，拦门沙外只能候着",
    "attempts_exhausted": "连着触浅，得派人下水看船底",
    "cost_ceiling": "煤仓见了底，风顺也开不动",
    "violations": "误入禁航区，先退出来再说",
    "tests_fail": "测深见红线，不敢再压舵",
    "acceptance_vote": "验收席意见不一，搁在锚地等仲裁",
    "reviews_vote": "引航意见不一，搁在锚地等仲裁",
    "goal": "目的港的灯不认这趟货",
}
NAUTICAL_UNKNOWN = "海图上没画这一带，先抛锚测深"
# 危害行的**标签**（1.33.1，2026-11-30 用户指出的逻辑错）：以前不管什么缘故，
# 这一行一律叫「触礁」——于是「出港文书没齐，拦门沙外只能候着」被记成了触礁。
# 船没撞上东西、只是等在拦门沙外，那不是触礁。标签按缘故给，⛔ 不再一个词盖全：
#   触礁／触浅＝真撞上了底；候潮＝等条件；缺煤＝钱不够；越界＝越权；候裁＝等人判。
NAUTICAL_HAZARD_LABEL = {
    "preflight_refused": "候潮",
    "attempts_exhausted": "触浅",
    "cost_ceiling": "缺煤",
    "violations": "越界",
    "tests_fail": "测浅",
    "acceptance_vote": "候裁",
    "reviews_vote": "候裁",
    "goal": "错港",
}
NAUTICAL_HAZARD_LABEL_FALLBACK = "受阻"

# ── 时代带（1.19.0）───────────────────────────────────────────────────────
# 本船的时代不钉死：一条船漂在 1877–1999 之间，船型／动力／设备都随这一段走。
# 规矩：**同一次任务内必须自洽**（呼号、助航设备、术语都按这一段的说法），
# 任务之间可以不同——换一张卡就是换一条船。时代由卡上的 `era`（可选）指定，
# 不给就按 task_id 确定性抽一段，所以同一张卡反复 status 永远是同一个时代。
ERA_BANDS = {
    "qing_late": {
        "range": "1877–1911", "ship": "木壳或铁壳沿海帆汽船，靠风也靠煤，水砣测深",
        "ship_en": "wooden or iron coastal sailing-steamer, wind and coal, hand-lead soundings",
        "nav": "磁罗经配灯浮与山头叠标，手抛水砣测深，旗语与号灯",
        "nav_en": "magnetic compass, lighted buoys and transit marks, hand lead for soundings, signal flags and lamps",
        "signal": "旗语与号灯，汽笛少见",
        "knows": "磁罗经、水砣、灯浮、叠标、旗语、号灯、蒸汽机、煤仓、帆索",
        "unknows": "雷达、测深仪、无线电、GPS、柴油、VHF、卫星",
        "knows_en": "the magnetic compass, the hand lead, lighted buoys, transit marks, signal flags, lamps, steam engines, coal bunkers, cordage",
        "unknows_en": "radar, echo sounders, wireless, GPS, diesel, VHF, satellites",
    },
    "republic_early": {
        "range": "1912–1937", "ship": "铁壳沿海汽船，烧煤，单螺旋桨",
        "ship_en": "iron coastal steamer, coal-fired, single screw",
        "nav": "回声测深仪每隔一阵打一次，磁罗经配灯浮与山头叠标",
        "nav_en": "echo sounder at intervals, magnetic compass, lighted buoys and transit marks",
        "signal": "旗语与汽笛",
        "knows": "回声测深仪、磁罗经、灯浮、叠标、汽笛、蒸汽机、煤仓",
        "unknows": "雷达、无线电、GPS、柴油、VHF、卫星",
        "knows_en": "the echo sounder, magnetic compass, lighted buoys, transit marks, steam whistles, steam engines, coal bunkers",
        "unknows_en": "radar, wireless, GPS, diesel, VHF, satellites",
    },
    "republic_late": {
        "range": "1937–1949", "ship": "沿海汽船，烧煤，机器老旧常要停机",
        "ship_en": "coastal steamer, coal-fired, old machinery often stopping",
        "nav": "贴着灯浮走，测深仪不离手，无线电时断时续",
        "nav_en": "hugging the lighted buoys, echo sounder always in hand, wireless often failing",
        "signal": "汽笛为主，灯语为辅",
        "knows": "测深仪、灯浮、无线电（时断时续）、汽笛、灯语、蒸汽机",
        "unknows": "雷达、GPS、柴油、VHF、卫星",
        "knows_en": "the echo sounder, lighted buoys, wireless (when it works), steam whistles, signal lamps, steam engines",
        "unknows_en": "radar, GPS, diesel, VHF, satellites",
    },
    "postwar": {
        "range": "1950–1979", "ship": "汽船与早期柴油机船混着用，铁壳，舱面刷得雪白",
        "ship_en": "steamers and early diesel ships mixed, iron hulls, decks scrubbed white",
        "nav": "雷达扫浮标，认左红右绿与尾灯，天文定位备份",
        "nav_en": "radar sweeping for buoys, red-right-green and stern lights, celestial fix as backup",
        "signal": "汽笛与无线电话",
        "knows": "雷达、测深仪、无线电话、天文定位、柴油机、汽笛",
        "unknows": "GPS、卫星、VHF 数字呼号、电子海图",
        "knows_en": "radar, the echo sounder, radiotelephone, celestial fixes, diesel engines, steam whistles",
        "unknows_en": "GPS, satellites, digital VHF calls, electronic charts",
    },
    "late": {
        "range": "1980–1999", "ship": "柴油机货轮，驾驶台有雷达与卫导",
        "ship_en": "diesel freighter, radar and satnav on the bridge",
        "nav": "雷达＋GPS，浮标与叠标照旧看一眼",
        "nav_en": "radar and GPS, buoys and transit marks still checked by eye",
        "signal": "VHF 与汽笛",
        "knows": "雷达、GPS、卫导、VHF、柴油机、电子海图",
        "unknows": "（本段已是终点，无后世设备；仍不点断然船型名）",
        "knows_en": "radar, GPS, satellite navigation, VHF, diesel engines, electronic charts",
        "unknows_en": "(this is the last band; no later devices — still never name a hull type outright)",
    },
}
ERA_ORDER = ("qing_late", "republic_early", "republic_late", "postwar", "late")


def era_for(record):
    """这张卡是哪一段的船：卡上写了 `era` 就用它，否则按 task_id 确定性抽一段。

    ⛔ 不读时钟：同一张卡反复 status 必须还是同一条船，否则「昨天烧煤今天用 GPS」就是事故。
    """
    key = (record or {}).get("era")
    if key in ERA_BANDS:
        return key
    digest = int(hashlib.sha256(
        (((record or {}).get("id") or "") + "|era").encode("utf-8")).hexdigest()[:8], 16)
    return ERA_ORDER[digest % len(ERA_ORDER)]

# ── 克苏鲁彩蛋（1.15.0 加）────────────────────────────────────────────────
# 风格取自洛夫克拉夫特那套「不可言说」的写法：不正面描写，只报一个不该出现的读数、
# 一次对不上的记录、一种只有值班员听见的动静；形容词成群，句子在关键处断开。
# ⚠️ 三条硬规矩：
#  ① 它只是显示层，⛔ 不进裁决、⛔ 不改 state，`--json` 里一个字都不出现；
#  ② 触发是**确定性**的（按 task_id＋state＋停因做哈希），同一张卡反复 `status` 看到的是同一句
#     ——⛔ 不用随机数，否则「昨晚看见异象、今早又没了」会让人怀疑自己记错；
#  ③ 频率低：航程中途约 4%，搁浅／各类失败约 22%，`AURORA_CTHULHU=always|never` 可强制开关。
CTHULHU_CHANCE = {"stuck": 220, "mid": 40}
CTHULHU_MID = (
    "测深仪空响了一声。屏幕还是 41.6，纸卷上却多出一行没人写过的读数。",
    "右舷外有东西跟了一阵，速度和我们一样。值班员记完，铅笔芯断了。",
    "雷达上多出一条不动的回波，位置始终在船底那一格。",
    "海图边角有块颜色不对。那不是本航次任何人的笔迹。",
)
CTHULHU_STUCK = (
    "船底传来三下叩击，间隔均匀。不像水压。",
    "测深仪报四米，锚链放出六十米，还没到底。",
    "船钟停在搁浅那一刻，之后没再走过。",
    "值班日志翻到搁浅前那页，字迹换了手。",
)



# ── 风物彩蛋（1.17.0 加，开放式）───────────────────────────────────────────
# 与「异象」分开：这一层写的是**这条航线上真有的东西**——风景／他船／天气／海物，
# 由一个「手笨、字也笨、但眼里有东西」的维护日志员记下来。它不制造任何项目含义：
# ⛔ 不写故障、不写天气危害、不写怪物。触发仍是确定性掷骰，内容可以由运行的 agent 现场生成。
# 频率：航程中途约 12%、靠泊后约 8%；搁浅不放风景（失败时该出现的是异象，不是晚霞）。
ATMOSPHERE_CHANCE = {"mid": 120, "committed": 80}
ATMOSPHERE_BUCKETS = ("scenery", "ships", "weather", "sea")
ATMOSPHERE_BUCKET_NAMES = {
    "scenery": "沿途风景（地理、昼夜光影、星空）",
    "ships": "遇见的船（可跨整个海洋文明史，以中国近海能出现的为多）",
    "weather": "天气（真实，但不影响航行）",
    "sea": "海域与海物（这带真有的鱼、贝、海兽）",
}
ATMOSPHERE_FALLBACK = {
    "scenery": (
        "嵊泗外面那串灯浮，一盏一盏数过去，数到第七盏时天就亮了。",
        "傍晚长江口浑水压在清水上面，界线像有人拿尺子划过，一会儿又散了。",
        "夜里北极星低低挂在桅顶左边，比昨天高了半指——往北走的全部凭据就这半指。",
        "日出在左舷偏后，海面一层铜色。值班员说这个季节就是这个方位，我记下来，怕明年忘。",
    ),
    "ships": (
        "下午遇一条招商局的江轮，烟囱把船名熏得看不清；它先拉了一声汽笛，我愣了愣才回。",
        "一条两烟囱的汽船从右舷过去，吃水比我们深，稳得让我记错了时辰，划掉重写。",
        "一条挂米字旗的货轮在北边慢吞吞地走，甲板上木头堆得像房子，我看了好一会儿才看明白。",
        "渔船队回港，几十条木壳船挤在一处，柴油味压过海腥味，我数了两遍没数清，就写了个「很多」。",
    ),
    "weather": (
        "海面起了一层薄雾，只到桅顶那么高，太阳一出来就收了。",
        "东南风三级，浪花只在船舷上舔一下，人站得稳。",
        "午后云从西边堆起来，到傍晚自己散了，一滴雨没落。",
        "梅雨天，空气湿得能拧出水，甲板一直没干过。",
    ),
    "sea": (
        "拖网捞上来一兜小黄鱼，混着几只梭子蟹，倒回海里时比上船时还精神。",
        "舟山外面有江豚跟船走，灰背，出水只露一个弧。",
        "带鱼群从水下过，探鱼仪上整片发白，像有人在纸上涂了一笔。",
        "嵊泗的贻贝苗绳一排排挂在水上，远看像另一条航道。",
    ),
}
# 他船方向的两层彩蛋（1.19.0）：「遇见的船」本来允许混时代，这里再往下分两级——
# 异代船（福船、沙船、飞剪船、盖伦……以中国近海能出现的为多）每千次约 140；
# 未来器物每千次约 20，写得越像记录越好：形状不对、没有桨没有烟、静默、不回应。
SHIPS_MIX = {"anachronism": 140, "future": 20}
SHIPS_ANACHRONISM = (
    "一条船从雾里出来，三道桅，帆横着挂、硬的，不像我们这种；走得比我们稳——不知道该叫什么，先记「三桅横帆，船身高」。",
    "一条船桅矮得很，底是平的，贴着浅滩走，船尾拖着一串草鞋似的东西；我写「平底、矮桅」，名字划掉了。",
    "一条船帆挂得满，压得极低，快得不讲道理，一会儿只剩一片帆影；先写「帆多得像翅膀」，划掉，改成「不像船该有的快」。",
    "一条船的船头画着两只眼睛，木头黑得发亮，吃水比看上去深得多；我看了半天，只敢写「船头有画」。",
    "远处横着一条大帆船，桅比船身还长，比例不对，看久了发晕；记下「桅高得不像话」，又疑自己没睡好。",
)
SHIPS_FUTURE = (
    "水面贴着一条白影过去，没有桅、没有烟、没有声音，尾迹细得像划痕；我不确定那算不算船，笔停在半空。",
    "有个东西在水上滑，流线，两头一样尖，看不出哪头是船头，转弯也不倾侧；写「像船」，又划掉，改「像一只放大的梭子」。",
    "一条东西过去，通身金属，没有一处像船，快过任何螺旋桨，整齐得让人不安；我合上本子又打开，只写「金属的，很快」。",
    "水面上浮着一片扁平的曲面，反着天光，靠近时极轻一声，像叹气；不知道该记天气还是船，两栏都写了。",
)
# 朔门古港层（1.19.0）：温州古城北门外的宋元港，2022 年度全国十大考古新发现。
# 8 座宋代码头（石包土心、木桩打底）、宋代福船沉船（龙骨、水密隔舱）、数十吨龙泉窑瓷片，
# 瓷片多无使用痕迹（贸易损耗），有的被拿去填路；江心屿双塔是古航标。
# 这一层给得不小气：每千次约 150。写它时只写「看见」，⛔ 不解释年代、⛔ 不写伤亡与求救。
SHUOMEN_CHANCE = 150
SHUOMEN_LINES = (
    "靠近朔门那一段，退潮后水底露出一截黑木头，像桅，也像码头的桩。",
    "一条船横在浅滩上，舱里全是碗，青的，一层压一层，没人去搬。",
    "码头边的滩上全是瓷片，踩上去咯吱响，像走在碎冰上。",
    "水下有一排木桩，整齐得不像自然长的，拴船用的那种，绳子早没了。",
    "一条老船斜插在泥里，船板一层压一层钉着，缝里塞着瓷，看不出船头船尾。",
    "退潮露出一段石砌的岸，石缝里嵌着碎瓷，抠出来一片，底上有个墨字。",
    "一条载满瓷器的老船在浅滩上搁住了，船身斜着，舱口的碗一只没碎，像刚装上去。",
)
# 江心双塔层（1.30.1，用户令 2026-11-27）：晚清段温州出发专属。
# 双塔自宋至清光绪塔顶常年燃灯，是瓯江千年航标，兼祈福；两塔重合即进入正确航道。
# ⛔ 只在本船是晚清段、且还在温州出港阶段（pending/planning）时写；其余时代／航段不写。
# 口吻仍是维护员「只写看见＋老辈人说」，⛔ 不写成考据文章；史实揉进见闻里。
# 触发确定性（seed 按 task_id＋state），同一张卡反复 status 同一句；概率约 45%。
PAGODA_CHANCE = 450
PAGODA_LINES = (
    "开船前望江心那两座塔，老辈人说，宋时候就在塔顶点灯了，一直点到光绪，夜里给进出港的船照路。",
    "江心双塔今天叠在一处了。跑船的都认这个：两座重成一座，就是进了瓯江的正道，不会走岔。",
    "塔顶的灯据说点了上千年，宋朝点的，清朝还在点。我不懂那些年月，只知道看见两塔重合，舵就稳了。",
    "老水手教我认瓯江口：江心两塔一前一后，等它们叠成一个影子，航道就对了，塔下还供着祈福的灯。",
)
PAGODA_LINES_EN = (
    "Before casting off I looked at the two pagodas on the river islet. The old hands say their lamps have burned since the Song, right through to the Guangxu years, guiding ships in and out.",
    "The twin pagodas line up today. Every pilot here knows it: when the two become one, you are in the right channel of the Ou river, and cannot go wrong.",
    "They say those tower lamps burned a thousand years, lit in the Song, still lit in the Qing. I know nothing of those dates; I only know that when the two towers overlap, the helm steadies.",
    "The old sailor taught me the river mouth: watch the two pagodas on the islet; when one hides the other, the channel is right, and there are lamps there for blessing as well as for guiding.",
)
# 阻塞期日志（1.22.0，用户令 2026-11-25）：**长阶段静默时屏幕不能是死的**。
# 实测：评审席跑 300 秒，屏幕上 300 秒一个字都没有，人以为卡死了。
# 光把子进程输出流式回显还不够——子进程自己也可能几十秒不吐一个字（模型在想）。
# 所以另起一个心跳线程：静默超过 SILENCE_TICK 秒就往 stderr 吐一条。
#
# 两类内容，按确定性掷骰选：
#   ① 沿途风景（复用 ATMOSPHERE 池）——与进度无关，纯粹淡化等待感；
#   ② **阻塞本身变成日志**（用户令）：迷雾打转、海带缠桨、锚链卡住……
#      ⛔ 这一层只写「船此刻的样子」，⛔ 不写「任务失败」「判据不过」——那是裁决层的事，
#      日志层抢着下结论就会变成假信号（§2.385 同族）。
# ⛔ 不进回执、不参与裁决、不影响任何判据。纯显示层。
SILENCE_TICK = 30          # 静默多少秒吐一条心跳（可用 AURORA_SILENCE_TICK 覆盖）
# 静默多久判「这一席不干活了」（2026-11-27 晚加，用户令）：
# 实测快照型水手 30 分钟零输出、零改动，只能等到 timeout_seconds=1800 才收场——
# 半小时里日志只有心跳风景，人无法判断是慢还是死。现在超时前先因静默收工：
# 只静默不再等满总超时，把「它是不是在干活」的判断提前到 10 分钟。
# ⛔ 0 或负数＝关掉这层（老行为：只等总超时）。
SILENCE_KILL = 600
BLOCKED_LINES = (
    "雾从东南上来，压得很低，桅顶都看不见了。船在原地打转，罗经晃得厉害，先记一笔。",
    "桨叶被海带缠住了，缠得紧，得停一会儿才能清。海面平得像块布，一点风都没有。",
    "锚链放到一半卡住了，铁锈和贝壳糊在一处。值班的说再等等，我就等着。",
    "潮水退得太急，船搁在浅滩上，船身斜着。等下一潮，急也没用。",
    "前面一片浑水，看不出深浅，探深锤放下去半天没到底。先停，别硬闯。",
    "风忽然停了，帆软下来贴在桅上。船不动，海面映着云，一动也不动。",
    "夜里起了涌，不大，但一直推着船往一边偏。舵要一直扶着，手都酸了。",
    "雾里听见别处有钟声，一下一下，不知道是哪条船。我们照着原航向慢慢走。",
    "船底蹭到什么东西，闷闷一声，像木头。停下来听了一会儿，没再响。",
    "海面上浮着一层油光，船走过去留下一道黑线，好久不散。",
    "网缠在舵上，解了半天。海鸟在桅上站着看，一点不怕人。",
    "浅滩的水色变了，绿得发浑。船速降下来，一点一点摸着走。",
)
_BLOCKED_STATE = {"last": 0.0, "n": 0}


def blocked_line(record, evidence, voice=None, directory=None):
    """阻塞期的一条日志：静默太久时吐一句。返回 None＝这次不吐。

    ⛔ 与 atmosphere_line 分开：那个是「航程中途偶尔看见的风景」，这个是「船停住了」。
    两者都只进显示层，但语气不同——风景可以轻快，阻塞必须承认「船没在走」。
    """
    mode = (os.environ.get("AURORA_ATMOSPHERE") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    if state not in {"implementing", "fixing", "testing", "reviewing"}:
        return None
    seed, _ = _roll(record, evidence, "blocked", 1000)
    idx = int(hashlib.sha256((seed + "|blocked").encode("utf-8")).hexdigest()[:8], 16)
    return BLOCKED_LINES[idx % len(BLOCKED_LINES)]


def _record_getter(directory):
    """返回一个「现在这张卡是什么状态」的取值函数，给心跳线程用。

    ⛔ 心跳线程里不能读盘太频繁：每 45 秒一次可以接受，但读失败必须静默降级——
    日志层不该因为读不到状态就把船弄停。
    """
    def _get():
        if not directory:
            return {"state": "implementing"}
        # ⛔ 路径实测（2026-11-25）：状态不在 `.aurora/state.json`，而在
        # `.aurora/tasks/<id>/task.json`。写错路径的后果是心跳永远拿不到 state，
        # 于是 `blocked_line` 一直返回 None——**日志层静默失效，且不报错**。
        # 这里按「先找 task.json，再退到 state.json」的顺序读，两个都没有就用默认。
        base = str(directory)
        candidates = []
        task_dir = os.environ.get("AURORA_TASK_DIR")
        if task_dir:
            candidates.append(os.path.join(task_dir, "task.json"))
        candidates.append(os.path.join(base, ".aurora", "state.json"))
        for path in candidates:
            try:
                if not os.path.exists(path):
                    continue
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and data.get("state"):
                    return data
            except Exception:  # noqa: BLE001
                continue
        return {"state": "implementing"}
    return _get


def _silence_tick():
    """心跳间隔（秒）。⛔ 下限 1 秒而不是 10 秒：自检要能在几秒内验到它真的会吐。"""
    try:
        return max(1, int(os.environ.get("AURORA_SILENCE_TICK") or SILENCE_TICK))
    except (TypeError, ValueError):
        return SILENCE_TICK



def _command_kind(command) -> str:
    """命令第一个可执行文件名 → 本机执行器形状（`channels` 表）。认不出返回空串。

    ⛔ 仓里不写任何执行器名：形状表在本机 `~/.aurora/channels.json` 的 `harnesses` 段。
    """
    table = channels.harness_table() if "channels" in globals() else {}
    for tok in re.split(r"[\s;&|]+", str(command or "")):
        name = os.path.basename(tok.strip("'\""))
        spec = table.get(name) if name else None
        if isinstance(spec, dict):
            return str(spec.get("kind") or "")
    return ""


def _is_snapshot(command) -> bool:
    """是不是「回执是一整包 JSON、跑完才吐」的缓冲型执行器。"""
    return _command_kind(command) == "json_snapshot"

def _silence_kill(command=None):
    """静默多久判「这一席不干活了」并终止（秒）。0 或负数＝关掉这层。

    快照型执行器（`run --json`）默认在结束时一次性给完整 JSON，stdout 静默不等于没在干活。
    这类缓冲回执默认不按静默判死，只受阶段总超时约束；其它流式命令仍 10 分钟。
    可用 AURORA_SILENCE_KILL（全局）或 AURORA_SNAPSHOT_SILENCE_KILL（只调缓冲席）覆盖。
    """
    try:
        if command and _is_snapshot(command) and "--json" in str(command):
            return int(os.environ.get("AURORA_SNAPSHOT_SILENCE_KILL") or 0)
        return int(os.environ.get("AURORA_SILENCE_KILL") or SILENCE_KILL)
    except (TypeError, ValueError):
        return SILENCE_KILL


# 空转判死（2026-12-01，用户令「在航中途某个角色失效就自动降级，别等空航」）：
# 缓冲型通道（`run --json` 之类）既不看 stdout 静默、又只受阶段总超时（常见 1 小时）约束，
# 于是一条挂死的通道能把整趟船陪站一小时才判红——这才是「等空航」的真正成本。
# 现在改看**物证**：stdout 有没有新字节、整组子进程 CPU 时间有没有涨、工作树有没有落盘。
# 三样都静止超过阈值 ⇒ 判空转、收工、交给降级链。
PROGRESS_KILL = 420          # 缓冲型通道：7 分钟既无输出也无落盘 ⇒ 判空转
PROGRESS_SAMPLE = 10         # 每 10 秒采一次物证（ps 与 git 都便宜）


def _stall_kill(command=None):
    """空转判死（秒）。0 或负数＝关掉这层。

    ⛔ 只对**缓冲型**通道默认开（`--json` 那种）：流式命令自有静默判死，再加一层会误杀。
    卡或环境可用 AURORA_PROGRESS_KILL 覆盖；卡面 `stall_kill_seconds` 亦可。
    """
    try:
        if command and _is_snapshot(command) and "--json" in str(command):
            return int(os.environ.get("AURORA_PROGRESS_KILL") or PROGRESS_KILL)
        return int(os.environ.get("AURORA_PROGRESS_KILL_STREAM") or 0)
    except (TypeError, ValueError):
        return PROGRESS_KILL


def _proc_group_cpu(pid):
    """整组子进程累计 CPU 秒（ps 的 pgid=pid）。查不到返回 None，⛔ 不抛。"""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pgid=,time="], capture_output=True,
                             text=True, timeout=8).stdout
    except Exception:  # noqa: BLE001
        return None
    total, found = 0.0, False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            if int(parts[0]) != pid:
                continue
        except ValueError:
            continue
        found = True
        try:
            sec = 0.0
            for seg in parts[1].split(":"):
                sec = sec * 60 + float(seg)
            total += sec
        except ValueError:
            pass
    return total if found else None


def _tree_sig(path):
    """工作树「有没有落盘」的粗指纹：改动文件数 + 最新 mtime + 总字节。

    优先走 git（实现阶段 cwd 就是 worktree，最准也最快）；不是仓才退回遍历，
    且遍历**限深限时**：看门狗自己的采样绝不能比它监视的进程还慢（实测 /tmp 全量
    遍历一次 40 秒，等于把判死窗口整段吞掉）。返回 None＝这次采不到。
    """
    try:
        if not path:
            return None
        p = Path(path)
        if not p.is_dir():
            return None
        r = subprocess.run(["git", "-C", str(p), "status", "--porcelain"],
                           capture_output=True, text=True, timeout=8)
        if r.returncode == 0:
            lines = r.stdout.splitlines()
            return "git:%d:%d" % (len(lines), hash("\n".join(lines)) & 0xFFFFF)
    except Exception:  # noqa: BLE001
        pass
    try:
        started = time.monotonic()
        newest, total, seen = 0.0, 0, 0
        stack = [(str(path), 0)]
        while stack and seen <= 3000 and time.monotonic() - started < 2.0:
            d, depth = stack.pop()
            try:
                entries = list(os.scandir(d))
            except OSError:
                continue
            for e in entries:
                seen += 1
                if seen > 3000:
                    break
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in {".git", "node_modules", "__pycache__"} and depth < 3:
                            stack.append((e.path, depth + 1))
                        continue
                    st = e.stat()
                except OSError:
                    continue
                newest = max(newest, st.st_mtime)
                total += st.st_size
        return "walk:%d:%.1f:%d" % (seen, newest, total)
    except Exception:  # noqa: BLE001
        return None



def _command_env(command, env=None):
    # 缓冲型执行器自带 20 分钟空闲自停；这一趟要的是阶段超时，所以注一个补丁把自停放宽。
    child_env = dict(os.environ if env is None else env)
    if not (_is_snapshot(command) and re.search(r"\srun\b", str(command))):
        return child_env
    patch = Path(__file__).with_name("snapshot_idle_patch.mjs")
    if not patch.is_file():
        return child_env
    flag = f'--import="{patch}"' if any(c.isspace() for c in str(patch)) else f"--import={patch}"
    options = child_env.get("NODE_OPTIONS", "").strip()
    if flag not in options:
        child_env["NODE_OPTIONS"] = f"{options} {flag}".strip()
    return child_env


def _human_dur(seconds: float) -> str:
    """秒数说成人话：45s / 3m20s / 1h02m。⛔ 不印裸秒数（1800 要人自己算）。"""
    total = int(max(0, seconds))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m{total % 60:02d}s"
    return f"{total // 3600}h{(total % 3600) // 60:02d}m"


def _heartbeat(state_ref, stage, record_getter):
    """心跳线程：子进程静默就报**硬数据**，气氛句只偶尔陪一句。

    2026-11-27 晚改（用户令）：以前每条心跳都是一句风景（「浅滩的水色变了…」），
    半小时里看不出「等了多久／还剩多少上限／子进程多久没吐字」。实测一艘船
    implement 跑 15 分钟零可读进度，人只能干等。现在每条先给时间账：

        ⏳ implement 已等 3m20s / 上限 30m（子进程静默 1m05s）

    氛围句保留但不占主位（每 4 条里 1 条），⛔ 不改任何判据。

    `state_ref`：`last`＝最近一次有输出的时刻；`done`＝主线程收工；
    `started`＝本阶段起跑时刻；`timeout`＝本阶段上限；`lines`＝已回显行数。
    ⛔ 用 daemon 线程：主线程一结束它就跟着死，不会拖住进程。
    """
    tick = _silence_tick()
    beated = 0
    last_beat = time.monotonic()
    while not state_ref.get("done"):
        time.sleep(min(1, tick / 3))
        if state_ref.get("done"):
            return
        # ⛔ 心跳**不许**回写 state_ref["last"]：那是「最后一次有输出」的时刻，
        # 心跳自己重置它，静默计时就永远是 0，静默看门狗一辈子不触发（2026-11-27 实测踩到）。
        now = time.monotonic()
        last_output = state_ref.get("last", now)
        if now - max(last_output, last_beat) < tick:
            continue
        idle = now - last_output
        last_beat = now
        beated += 1
        started = state_ref.get("started") or now
        elapsed = now - started
        budget = state_ref.get("timeout")
        budget_txt = f" / 上限 {_human_dur(budget)}" if budget else ""
        quip = ""
        if beated % 4 == 0:
            try:
                record = record_getter() or {}
                quip = "　" + (blocked_line(record, None, directory=state_ref.get("dir")) or "")
            except Exception:  # noqa: BLE001
                quip = ""
        line = (f"⏳ {stage} 已等 {_human_dur(elapsed)}{budget_txt}"
                f"（子进程静默 {_human_dur(idle)}，已回显 {state_ref.get('lines', 0)} 行）{quip}")
        try:
            sys.stderr.write("    │ " + line + "\n")
            sys.stderr.flush()
        except (BrokenPipeError, ValueError):
            return
        # GUI 读的是 loop.log（2026-11-29 教师令改）：心跳**逐条**落盘——
        # 以前每 5 条落 1 条（30s 心跳 ⇒ 150s 才一条日志），400s 只剩 2 条，
        # 航海日志颗粒度粗到没法看。心跳只占一行且是硬数据，不刷屏；子进程
        # 输出已由 _pump 单独镜像，这里不再叠「不逐条灌日志」的旧顾虑。
        if state_ref.get("dir"):
            try:
                log(Path(state_ref["dir"]), line)
            except Exception:  # noqa: BLE001
                pass
        # 航海现场句复述（1.32.x 教师令）：每 10 条心跳（30s×10＝约 5 分钟）把 agent
        # 写的船位/星位/天光/旁白/呼号回声复述进 loop.log——以前这些演绎只在 status 与
        # run 靠岸才出现，过程日志里一行都没有。⛔ 只取现场句行、真值锚点照旧带在行尾，
        # 不取来源账/投递账这类已在别处有的真值行；取不到 record 就静默跳过。
        if beated % 10 == 0 and state_ref.get("dir"):
            try:
                _rec = record_getter() or {}
                _block = nautical_block(_rec, {}, {}, {},
                                        directory=Path(state_ref["dir"]), label="loop")
                for _ln in _block:
                    if _ln.startswith(("船位", "星位", "天光", "旁白", "呼号回声")):
                        log(Path(state_ref["dir"]), "⚓ " + _ln)
            except Exception:  # noqa: BLE001
                pass


# 浙南沿海口气（1.19.2）：温州一带的说法，仅供中文日志。每千次约 500 —— 一半的卡带家乡味。
# ⛔ 只借词与口气，不注音、不整段方言化；看不懂的词在写入端拒。底本见 references/浙南沿海用语.md。
LOCAL_VOICE_CHANCE = 500
LOCAL_BAN = ("娒", "老安", "恁", "箇", "方言注音", "用温州话")
FLAVOR_MAX = 48
ANOMALY_MAX = 60
# 两层共用的禁词：任何把「项目出问题」读成风景、或把风景读成灾祸的写法都拒。
SLOT_BAN = (
    "故障", "报错", "失败", "超时", "回滚", "崩溃", "异常", "错误", "重试",
    "exception", "error", "fail", "timeout", "retry", "stack",
    "风暴", "台风", "大浪", "巨浪", "暴雨", "浓雾", "能见度", "触礁", "搁浅",
    "怪物", "鬼", "血", "尸", "触手", "咒", "祭",
    "项目", "代码", "测试", "评审", "部署", "接口", "仓库",
    "pending", "planning", "implementing", "fixing", "testing", "reviewing",
    "ready_to_commit", "committed", "cancelled", "stuck",
    "!", "！",
)
# 记录员不是船史专家：他只能写看得见的形状，再犹豫地猜一句。⛔ 不点断然的船型名。
SHIP_NAME_BAN = (
    "福船", "沙船", "广船", "鸟船", "飞剪船", "盖伦", "卡拉维尔", "克拉克帆船",
    "junk", "clipper", "galleon",
)
# 异象层额外要求：它必须是一处「对不上的记录」，不是一段恐怖描写。
ANOMALY_NEED = ("读数", "记录", "笔迹", "钟", "海图", "回波", "日志", "纸", "名", "声", "影")
# 英文版一律用**威妥玛式／当时通行的罗马化**，⛔ 不用汉语拼音：日志的年代感就在这套拼法里。
# （上海、宁波这类早已定型的写法本来就是通行式，照用。）
WADE_GILES = {
    "温州": "Wenchow", "浙江": "Chekiang", "瓯江": "Ou-chiang", "瓯江口": "the Ou-chiang mouth",
    "洞头": "Tungt'ou", "洞头列岛": "the Tungt'ou islands", "台州": "T'aichou", "台州湾": "T'aichou Bay",
    "舟山": "Chusan", "舟山渔场": "the Chusan fishing grounds", "嵊泗": "Sheng-ssu",
    "杭州湾": "Hangchow Bay", "长江": "the Yangtze", "长江口": "the Yangtze estuary",
    "吴淞": "Woosung", "吴淞口": "Woosung", "黄浦江": "the Whangpoo", "上海": "Shanghai",
    "宁波": "Ningpo", "定海": "Tinghai", "东海": "the East China Sea",
}
# 拼音写法 → 应改成什么。英文句子里见到这些词直接拒，并给出正字。
PINYIN_FORMS = {
    "wenzhou": "Wenchow", "zhejiang": "Chekiang", "dongtou": "Tungt'ou", "taizhou": "T'aichou",
    "zhoushan": "Chusan", "shengsi": "Sheng-ssu", "hangzhou": "Hangchow",
    "huangpu": "Whangpoo", "wusong": "Woosung", "ningbo": "Ningpo", "dinghai": "Tinghai",
    "oujiang": "Ou-chiang", "ou jiang": "Ou-chiang", "changjiang": "the Yangtze",
}
EN_BAN = (
    "failure", "failed", "error", "exception", "timeout", "retry", "rollback", "crash",
    "storm", "typhoon", "gale", "hurricane", "heavy sea", "fog bank", "monster", "ghost",
    "blood", "corpse", "tentacle", "project", "codebase", "deploy", "pipeline",
    "pending", "implementing", "testing", "reviewing", "committed", "stuck",
)
FLAVOR_MAX_EN = 120
# 英文提示词里也得报英文船位，⛔ 不能把中文地名塞进英文句子里。
NAUTICAL_PLACE_EN = {
    "pending": "off the Ou-chiang mouth, waiting for the tide",
    "planning": "crossing the bar, outward bound",
    "implementing": "between the Tungt'ou islands and T'aichou Bay, full speed",
    "fixing": "back on the helm, taking soundings again",
    "testing": "off T'aichou Bay, on the sounding line",
    "reviewing": "on the Chusan fishing grounds, lookout reporting the lights",
    "ready_to_commit": "off Woosung, waiting for the pilot",
    "committed": "moored at Shanghai",
    "cancelled": "turned about for Wenchow",
    "stuck": "anchored mid-channel, awaiting help",
}
SEASON_EN = {"初春": "early spring", "梅雨": "the plum rains", "盛夏": "high summer",
             "秋汛": "the autumn run", "冬汛": "the winter run", "隆冬": "deep winter"}


# 可写的显示层槽位：flavor/anomaly 是老两名，place/star/light 是 1.29.5 扩的航海三行，
# hail_echo 是 1.32.x 加的呼号回声（⛔ 真值呼号仍由状态机出，agent 只写显示层附言）。
# ⛔ 呼号真值、危害行（标签＋缘故）、来源账、投递账不在此列，agent 写不了。
_SLOT_FILES = {
    "flavor": "atmosphere", "anomaly": "anomaly",
    "place": "place", "star": "star", "light": "light",
    "hail_echo": "hail_echo",
}
# 各槽字数上限：航海三行比旁白短，逼它写所见、不写感想（1.32.x 放宽到 48 给演绎留空间）。
SLOT_MAX = {"flavor": 48, "anomaly": 60, "place": 48, "star": 48, "light": 48,
            "hail_echo": 48}


def _slot_name(slot, lang="zh"):
    base = _SLOT_FILES.get(slot, "atmosphere")
    return base + (".en" if lang == "en" else "")


def slot_file(directory, slot, lang="zh"):
    return directory / "evidence" / (_slot_name(slot, lang) + ".txt")


def validate_slot_text(slot, text, lang="zh"):
    """这两层都只进显示层，所以校验放在写入端：⛔ 不许把未校验的话印给人看。

    返回 (ok, why)。拒的理由要具体到词，好让人知道改哪。
    """
    line = (text or "").strip()
    if not line:
        return False, "空的"
    if "\n" in line or "\r" in line:
        return False, "只写一句，不要换行"
    if "[" in line or "]" in line:
        return False, "⛔ 不写方括号——那是真值锚点，由代码生成，轮不到现场写作"
    limit = SLOT_MAX.get(slot, FLAVOR_MAX)
    if lang == "en" and slot == "flavor":
        limit = FLAVOR_MAX_EN
    if len(line) > limit:
        return False, f"太长（{len(line)} 字，上限 {limit}）"
    # 航海三行的专属限制：⛔ 不许编坐标数字、不许伪天文、不许把天光写成灾祸。
    if slot == "place" and re.search(r"\d", line):
        return False, "船位地名只写所见（山、湾、岙、滩、灯浮），⛔ 不写经纬度数字——那是状态真值"
    if slot == "star" and re.search(r"\d", line):
        return False, "星位只写认向所见的方位，⛔ 不写度数数字——那是天文常识，代码里已有"
    if slot == "light":
        for word in ("看不清", "看不见", "伸手不见", "白茫茫", "漆黑一片"):
            if word in line:
                return False, f"天光写的是正常能见度下的光，⛔ 不写「{word}」这种妨航的能见度"
    low = line.lower()
    if lang == "en":
        for pinyin, proper in PINYIN_FORMS.items():
            if pinyin in low:
                return False, (f"用了拼音「{pinyin}」——英文版地名一律用威妥玛式／当时通行写法："
                               f"改成 {proper}")
        for word in EN_BAN:
            if word in low:
                return False, f"用了「{word}」——这一层不写故障、不写天气危害、不写怪物，也不报状态名"
        if slot == "flavor":
            for word in SHIP_NAME_BAN:
                if word in low:
                    return False, (f"点了船型名「{word}」——记录员不是船史专家：先写看得见的形状"
                                   "（几道桅、帆怎么挂、吃水、烟囱、船头有没有画），再犹豫地猜一句「像是……」")
        return True, ""
    for word in SLOT_BAN:
        if word.lower() in low:
            return False, f"出现了「{word}」——这层不写故障、不写天气危害、不写怪物，也不报状态名"
    if slot == "flavor":
        for word in LOCAL_BAN:
            if word in line:
                return False, (f"用了「{word}」——外人看不懂：浙南口气只借词与句式，不用方言记音，"
                               "也不写「用温州话讲就是」这类注解")
        for word in SHIP_NAME_BAN:
            if word in line:
                return False, (f"点了船型名「{word}」——记录员不是船史专家：先写看得见的形状"
                               "（几道桅、帆怎么挂、吃水、烟囱、船头有没有画），再犹豫地猜一句「像是……」")
    if slot == "anomaly" and not any(word in line for word in ANOMALY_NEED):
        return False, ("异象必须落在「对不上的记录」上：句子里要有 "
                       + "／".join(ANOMALY_NEED[:6]) + " 里至少一个")
    return True, ""


def read_slot(directory, slot, lang="zh"):
    """读 agent 现场写的那一句；没有、或没过校验就返回 None（回落到固定池）。"""
    if directory is None:
        return None
    path = slot_file(directory, slot, lang)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    ok, _ = validate_slot_text(slot, first, lang)
    return first if ok else None


def _roll(record, evidence, tag, chance):
    """确定性掷骰：seed 只由 task_id＋state＋停因拼成，⛔ 不读随机数、不读时钟。"""
    state = record.get("state", "pending")
    seed = "{}|{}|{}|{}".format(record.get("id") or "", state,
                               (evidence or {}).get("reason") or "", tag)
    digest = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    return seed, digest % 1000


def atmosphere_line(record, evidence, voice=None, directory=None):
    """风物彩蛋：一条维护日志。返回 None＝这次不写。

    内容优先用 agent 现场写的那句（`atmosphere --set`），否则从固定池里确定性抽一句。
    池按四个方向分桶，先按 seed 选桶再选句，所以不同卡看到的是不同的东西。
    """
    mode = (os.environ.get("AURORA_ATMOSPHERE") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    # 江心双塔（晚清专属，温州出港）：在通用 state 门槛之前判，让 pending/planning 也有旁白。
    if era_for(record) == "qing_late" and state in {"pending", "planning"}:
        pagoda_seed, pagoda_roll = _roll(record, evidence, "pagoda", PAGODA_CHANCE)
        if pagoda_roll < PAGODA_CHANCE:
            return PAGODA_LINES[
                int(hashlib.sha256((pagoda_seed + "|pick").encode("utf-8")).hexdigest()[:8], 16)
                % len(PAGODA_LINES)], "zh"
    if state == "committed":
        chance = ATMOSPHERE_CHANCE["committed"]
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        chance = ATMOSPHERE_CHANCE["mid"]
    else:
        return None
    seed, roll = _roll(record, evidence, "atmosphere", chance)
    if mode != "always" and roll >= chance:
        return None
    custom = read_slot(directory, "flavor")
    if custom:
        return custom, "zh"
    custom_en = read_slot(directory, "flavor", "en")
    if custom_en:
        return custom_en, "en"
    bucket = ATMOSPHERE_BUCKETS[
        int(hashlib.sha256((seed + "|bucket").encode("utf-8")).hexdigest()[:8], 16)
        % len(ATMOSPHERE_BUCKETS)]
    mix_port = int(hashlib.sha256((seed + "|shuomen").encode("utf-8")).hexdigest()[:8], 16) % 1000
    if mix_port < SHUOMEN_CHANCE:
        return SHUOMEN_LINES[
            int(hashlib.sha256((seed + "|portpick").encode("utf-8")).hexdigest()[:8], 16)
            % len(SHUOMEN_LINES)], "zh"
    if bucket == "ships":
        mix = int(hashlib.sha256((seed + "|mix").encode("utf-8")).hexdigest()[:8], 16) % 1000
        if mix < SHIPS_MIX["future"]:
            bucket_pool = SHIPS_FUTURE
        elif mix < SHIPS_MIX["future"] + SHIPS_MIX["anachronism"]:
            bucket_pool = SHIPS_ANACHRONISM
        else:
            bucket_pool = ATMOSPHERE_FALLBACK["ships"]
        return bucket_pool[
            int(hashlib.sha256((seed + "|shippick").encode("utf-8")).hexdigest()[:8], 16)
            % len(bucket_pool)], "zh"
    pool = ATMOSPHERE_FALLBACK[bucket]
    return pool[int(hashlib.sha256((seed + "|pick").encode("utf-8")).hexdigest()[:8], 16)
                % len(pool)], "zh"


def _atmosphere_prompt_en(record, place, lat, state, light, entry):
    """英文版提示词：同样的四方向与硬规矩，地名全部走威妥玛式。"""
    light_en = {"夜航": "night watch", "天将亮未亮": "before daybreak", "昼航": "daylight watch"}[light]
    place_en = NAUTICAL_PLACE_EN.get(state, state)
    era = ERA_BANDS[era_for(record)]
    lines = [
        "You keep the maintenance log of a small coastal freighter. Your hand is clumsy, your prose is",
        "clumsier, and your eye is better than both. Write one entry for today, one or two sentences,",
        "at most 120 characters, from one of four directions only:",
        "",
        f"Facts for this entry: the ship is {place_en}" + (f", lat. {lat:.1f}°N" if lat else "")
        + f"; season {SEASON_EN.get(_season(time.localtime().tm_mon), 'the season')}; {light_en}."
        + f" Present state: {state}.",
        "",
        f"This passage the ship is a {era['range']} vessel: {era['ship_en']}; aids: {era['nav_en']}.",
        "Within one task nothing may change: era, hull, aids and vocabulary stay of that band.",
        "Changing cards is changing ships; changing ships inside one card is an error.",
        f"Your knowledge stops at this era: you know {era['knows_en']} — but {era['unknows_en']} are beyond you,",
        "names you have never heard. If a ship you meet carries such a thing, describe only the shape you",
        "see (a dark disc that never turns, a mast that gives off no smoke): never name the later device.",
        "",
        "· scenery: landfalls, day and night light, the stars overhead",
        "One source you may use fairly often: the old harbour of Shuo-men, outside the north gate of",
        "Wenchow. Song piers of stone packed with earth over wooden piles, Fukien traders with water-",
        "tight bulkheads lying in the mud, tens of tons of Lung-ch'üan celadon shards — most never used,",
        "some carted in to fill the road. The twin pagodas on the river island were the landfall mark.",
        "Write the wooden piles and stone revetment at low water, bowls stacked in a broken hull, a",
        "celadon-laden ship aground on a shoal. Only that it was seen: no dates explained, no injuries,",
        "no rescue, no salvage, and it never alters the ship's course.",
        "If this passage is of the late Qing and still leaving Wenchow: the twin pagodas on the islet are",
        "the Ou river's thousand-year beacon — lamps burned on their tops from the Song through the",
        "Guangxu years, guiding ships in and out, blessing as well as guiding. Old hands say that when",
        "the two towers overlap into one, you are in the right channel. Write it in the keeper's own",
        "voice ('the old hands say', 'lit for a thousand years they say'): never a historian's essay.",
        "",
        "When you write a ship, put the keeper's own reaction in it — surprise, disbelief, confusion,",
        "losing track of the time — carried by one small act of the hand: rubbing the eyes, the pencil",
        "stopping, a line crossed out and written again, counting twice and giving up. No exclamation",
        "marks, no verdicts like \"it was terrifying\".",
        "You keep a log, you are no ship historian: never name a type outright (no junk, no clipper, no",
        "galleon, no Sha-ch'uan). Write what the eye catches — how many masts, square or fore-and-aft sails,",
        "stiff or soft canvas, flat or deep hull, draught, funnels, what the bow and stern look like, eyes",
        "painted on the bow — and then guess at it, unsure: \"something like …\", \"I do not know what to",
        "call it\", \"wrote down flat-bottomed, low-masted, crossed the name out\". Getting it wrong is right.",
        "· shipping met: other vessels — and eras may be mixed across the whole history of the sea,",
        "  weighted towards what these waters could actually show: three-masted square-rigged hulls,",
        "  flat-bottomed low-masted craft, a bow with painted eyes, canvas piled like wings, a hull",
        "  faster than any hull should be, masts absurdly tall for the length, China Merchants' steamers.",
        "  More rarely something that belongs to no period at all: a white shape gliding flush with",
        "  the water, no masts, no smoke, no sound, a hull that answers no rule of hydrodynamics.",
        "  That is the easter egg, not a research error. Write only that it was seen: it never comes",
        "  close, never answers, leaves no reading, changes neither speed nor course — and the ship",
        "  herself never mixes.",
        "· weather: real, but mild — it must never suggest the voyage is in trouble",
        "· sea and its creatures: fish, shellfish, marine mammals actually found here",
        "",
        "Real things you may use, in the spelling of the period:",
        "the Ou-chiang mouth and its bar (tide must be waited for), the Tungt'ou islands, T'aichou Bay",
        "full of nets, the Chusan fishing grounds, Sheng-ssu's mussel ropes, Hangchow Bay's big tides",
        "and muddy water, the Yangtze estuary where fresh meets salt, the pilot at Woosung.",
        "Fish and creatures here: large and small yellow croaker, hairtail, swimming crab, cuttlefish,",
        "the finless porpoise, Sheng-ssu mussels. Ships of the time: China Merchants' river steamers,",
        "Nisshin Kisen liners, British freighters under the flag, fleets of wooden fishing junks.",
        "",
        "Hard rules: no failures, errors, timeouts, retries, rollbacks; no project, codebase, deploy;",
        "no state names or state codes; no monsters, ghosts, blood, tentacles;",
        "no storm, typhoon, gale, heavy sea, dense fog, poor visibility; no titles, no quotes, no explaining,",
        "no reflection longer than the event itself.",
        "",
        "PLACE NAMES: always Wade-Giles or the established spelling of the period — Wenchow, Chekiang,",
        "Tungt'ou, T'aichou, Chusan, Sheng-ssu, Hangchow Bay, the Yangtze, Woosung, the Whangpoo, Ningpo,",
        "Tinghai. Pinyin (Wenzhou, Zhejiang, Dongtou, Zhoushan, Shengsi, Hangzhou) is refused outright.",
        "",
        ("This card already has: " + entry) if entry else "This card has no entry yet (a fixed pool line will be used).",
        "Write it in: python3 scripts/aurora.py atmosphere --task <id> --lang en --set 'your line'",
    ]
    return "\n".join(lines)


def _season(month):
    return ("初春" if month in (2, 3, 4) else "梅雨" if month in (5, 6)
            else "盛夏" if month in (7, 8) else "秋汛" if month in (9, 10)
            else "冬汛" if month in (11, 12) else "隆冬")


def local_voice(record, evidence):
    """这一张卡的日志要不要带浙南口气：确定性掷骰，一半一半。"""
    return _roll(record, evidence, "voice", LOCAL_VOICE_CHANCE)[1] < LOCAL_VOICE_CHANCE


def atmosphere_prompt(record, directory=None, lang="zh", slot="flavor"):
    """给运行的 agent 的开放式提示词：把这张卡的现在填进去，硬规矩列在最后。

    slot 决定写哪一行：flavor/anomaly 走长提示词，place/star/light 走各自的短提示词。
    """
    evidence = record.get("evidence") or {}
    state = record.get("state", "pending")
    place, lat, _ = NAUTICAL_STATE.get(state, (state, None, ""))
    era = ERA_BANDS[era_for(record)]
    hour = time.localtime().tm_hour
    light = "夜航" if hour >= 19 or hour < 5 else ("天将亮未亮" if hour < 7 else "昼航")
    entry = (read_slot(directory, slot, lang) if directory else None)
    if lang == "en":
        return _atmosphere_prompt_en(record, place, lat, state, light, entry)
    # 航海四行（船位/星位/天光/呼号回声）：短提示词，各给各的限制，⛔ 不灌旁白那套船史考据素材。
    # 1.32.x 教师令放开演绎：多给现场锚点与口气提示，字数 32/40→48，⛔ 真值锚点仍由代码出。
    _nav_prompts = {
        "place": [
            f"维护日志记录员写船位这一行：此刻船在 {place}。",
            "只写你眼睛看得见的定位凭据：山头、岙口、滩涂、灯浮、叠标、岸线、水的颜色、潮的走向，一句、48 字内。",
            "⛔ 不写经纬度数字（那是状态真值，代码里已有）；⛔ 不写故障、天气危害、怪物、状态名；",
            "⛔ 不点断然船型名；写所见即可，像随手记的一笔——可以带一点犹豫（`像到了…`／`还没看见…`），比干报地名活。",
        ],
        "star": [
            "维护日志记录员写星位这一行：夜里靠北极星认向。",
            "只写你抬头看见的认向凭据与心里的把握：北极星、北斗、云缝里露出的星、地平线的光，一句、48 字内。",
            "⛔ 不写度数数字（天文常识代码里已有）；⛔ 不写故障、怪物、状态名；",
            "⛔ 不故作考据；写「看着像在正北」「云厚了，星只露一点」这种带一点不确定的口气最好。",
        ],
        "light": [
            f"维护日志记录员写天光这一行：此刻是{light}。",
            "只写正常能见度下你看见的光：天色、日头、灯浮亮起来、水面反光、云边、岸上的灯火，一句、48 字内。",
            "⛔ 不写妨航的能见度（看不清／看不见／白茫茫／漆黑一片）；⛔ 不写天气危害、故障、状态名；",
            "⛔ 不写风暴台风大浪暴雨浓雾；只写看得见的光，带一点笨和好看，别写成气象报告。",
        ],
        "hail_echo": [
            f"维护日志记录员听见了对方的呼号：{NAUTICAL_STATE.get(state, (state, None, ''))[2] or '（静默）'}。",
            "把那句听来的话在心里过一遍，写你的回声：听清了什么、没听清什么、这一句让你想起什么，一句、48 字内。",
            "⛔ 不改写、不引用呼号原文里的英文（那是真值，另一行已有）；⛔ 不写故障、怪物、状态名；",
            "写「听是听见了，没大听清，像在说稳住」这种带一点迟钝的回声最好，别写成翻译。",
        ],
    }
    if slot in _nav_prompts:
        nav = _nav_prompts[slot]
        nav += ["", "硬规矩：一句、不加标题、不加引号、不自称别的身份；写完像随手记的一笔。", ""]
        nav.append(("本卡已有的一句：" + entry) if entry else "本卡还没有现场写的一句（会用固定写法）。")
        nav.append(f"写进去：python3 scripts/aurora.py atmosphere --slot {slot} --task <id> --set '你写的那句'")
        return "\n".join(nav)
    lines = [
        "你是一条沿海货轮的维护日志记录员：手笨，字也笨，可眼里有东西。",
        "",
        f"今天这一条要记的真事：船位 {place}" + (f"（北纬 {lat:.1f}°）" if lat else "")
        + f"，{_season(time.localtime().tm_mon)}，{light}，当前状态 {state}。",
        "",
        f"本船这一趟是 {era['range']} 的船：{era['ship']}；助航：{era['nav']}；联络：{era['signal']}。",
        "⛔ 同一次任务里不许换船：时代、船型、助航设备、术语都按这一段说，换卡才是换船。",
        f"你的认知只到这个年代：认得 {era['knows']}；{era['unknows']} 这些东西你听都没听过——",
        "就算遇见的船上真有，也只写你看见的形状（一个不亮的圆盘、一根不冒烟的杆子），⛔ 不叫出后世的名字。",
        "",
        "只写一件小事，一句到两句，不超过 48 字，从下面四个方向里挑一个：",
    ]
    for key in ATMOSPHERE_BUCKETS:
        lines.append(f"· {ATMOSPHERE_BUCKET_NAMES[key]}")
    lines += [
        "",
        "温州到上海这条航线可以用的真东西：瓯江口拦门沙与候潮、洞头列岛、台州湾的渔网、",
        "舟山渔场与嵊泗的贻贝苗绳、杭州湾的潮差与浑水、长江口的咸淡交界、吴淞口的引航员；",
        "这带真有的：大黄鱼、小黄鱼、带鱼、梭子蟹、曼氏无针乌贼、江豚、嵊泗贻贝。",
        "遇见的船要带上记录员自己的反应：惊讶、发愣、不敢确定、看得忘了记时间。用一个小动作带出来",
        "（揉了揉眼睛、笔停了一下、写完又划掉、数了两遍没数清），⛔ 不堆感叹号，⛔ 不写「太可怕了」这种点评。",
        "你只是个记日志的，不是船史专家：⛔ 不点断然的船型名（福船、沙船、广船、飞剪船、盖伦一律不许写）。",
        "先写看得见的形状——几道桅、帆横挂还是纵挂、帆是硬的还是软的、底是平的还是深的、吃水多深、",
        "有没有烟囱、船头船尾什么样子、船头有没有画眼睛——再犹豫地猜一句：「像是……」「不知道叫什么」「先记「平底、矮桅」」。",
        "猜错了也不要紧，猜错才像真的。",
        "海面上可能出现的样子（只写形状，不点名字）：三道桅横帆的大船、平底矮桅的、船头画眼睛的、",
        "帆多得像翅膀、快得不像船该有的快、桅比船身还长比例不对的；以及招商局的江轮、日清汽船的班轮、",
        "挂米字旗的货轮、回港的木壳渔船。",
        "另有一路素材可以常常用（概率不小）：温州朔门古港。宋元港，在北门之外，江对面是江心屿双塔，",
        "当年船就靠那两座塔对船位。那里挖出过 8 座宋代码头（石包土心，底下打一排木桩）、",
        "宋代福船沉船（龙骨、水密隔舱）、几十吨龙泉窑瓷片，成堆的碗大多没使过，有的被拿去填路；",
        "还有木石组合的船锚、写着墨字的碗底。可以写退潮露出的木桩与石岸、舱里压着的青碗、",
        "搁在浅滩上的载瓷老船。⛔ 只写看见：⛔ 不解释年代、⛔ 不写伤亡、求救、打捞，⛔ 不改变本船航向。",
        "若本卡是晚清段、还在温州出港：江心屿双塔是瓯江千年航标——自宋至清光绪，塔顶常年燃灯，",
        "引导船只进出港，兼祈福；老辈人说两塔重合（叠成一个影子）就是进了瓯江正确航道。",
        "写它仍用记录员的口气（「老辈人说」「据说点了上千年」），⛔ 不写成考据文章。",
        "",
        "更低的概率会出现不属于这一段的东西：贴水滑行、没有桅没有烟、形状说不出道理——",
        "那是彩蛋，不是考据错误。遇见它时，先别断定那是船：写「我不确定那算不算船」「不知道该记在天气还是船」，",
        "记下它像什么（像一只放大的梭子、一片反着天光的曲面），再停笔。⛔ 不靠近、不回应、不给读数、不留痕迹、",
        "⛔ 不因此改变航速或航向；本船自己更不许混。",
        "",
    ]
    if local_voice(record, evidence):
        lines += [
            "",
            "这一条换个口气：按浙南沿海（温州一带）的说法写，懂吴语的人听得出家乡味，旁人也不至于看不懂。",
            "可以用的词：天光（早上／早饭）、日昼（中午／午饭）、黄昏（傍晚／晚饭）、接力（午后点心）、",
            "明朝（明天）、该年（今年）、旧年（去年）、岙（小湾，能泊船）、涂（滩涂）、落涂（下滩）、",
            "埠头（码头）、山头（当陆标看的山）、水口（航道口）、起流头（潮头起来了）、小流水（潮差小的日子）、",
            "候潮、涨水、退水、平潮、讨海、船老大、老轨（轮机长）、引水（领港）、缆、索。",
            "老话可当骨头用一句：初一十五两头潮、八月十五大水潮、潮涨吃鲜潮落点咸、行船不等爸、驶船全靠四边风。",
            "⛔ 只借几个词和短句的口气，一句里这类词不超过两个，不整段方言化；",
            "⛔ 不用外地人看不懂的（娒、老安、恁、箇、渠），⛔ 不写「用温州话讲就是……」这种注解；",
            "⛔ 不注音。细则见 references/浙南沿海用语.md。",
        ]
    lines += [
        "硬规矩：⛔ 不写故障、报错、失败、超时、回滚、崩溃；⛔ 不写项目、代码、测试、评审、部署；",
        "⛔ 不出现状态名或英文状态码；⛔ 不写怪物、鬼、血、触手；",
        "⛔ 天气只写不影响航行的那种（不写风暴、台风、大浪、暴雨、浓雾、能见度不足）；",
        "⛔ 不解释、不加标题、不加引号、不自称「我」以外的身份；⛔ 不写第二句以上的感慨。",
        "写完像人随手记的一句，带一点笨，带一点好看。",
        "⛔ 英文版（--lang en）：地名一律用威妥玛式／当时通行写法——Wenchow（温州）、Chekiang（浙江）、",
        "Tungt'ou（洞头）、T'aichou（台州）、Chusan（舟山）、Sheng-ssu（嵊泗）、Hangchow Bay（杭州湾）、",
        "the Yangtze estuary（长江口）、Woosung（吴淞）、the Whangpoo（黄浦江）；⛔ 不用拼音。",
        "",
        ("本卡已有的一句：" + entry) if entry else "本卡还没有现场写的一句（会从固定池里抽）。",
        "写进去：python3 scripts/aurora.py atmosphere --task <id> --set '你写的那句'",
    ]
    return "\n".join(lines)


def atmosphere_cli(repo, task_id, slot="flavor", set_text=None, clear=False,
                   as_json=False, prompt_only=False, lang="zh"):
    """把「开放式彩蛋」的接口摆出来：看提示词／写一句／撤一句。

    ⛔ 这一层只进显示层：不写进回执、不参与裁决、`--json` 里也不出现。
    """
    task, directory = _load_one_task(repo, task_id)
    record = read_json(directory / "task.json")
    path = slot_file(directory, slot, lang)
    entry = read_slot(directory, slot, lang)
    raw = None
    if path.exists():
        try:
            raw = next((ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
                        if ln.strip()), None)
        except OSError:
            raw = None
    if clear:
        try:
            path.unlink()
        except OSError:
            pass
        entry, raw = None, None
    if set_text is not None:
        ok, why = validate_slot_text(slot, set_text, lang)
        if not ok:
            raise AuroraError(
                f"{slot} 这句没过校验：{why}",
                fix=(f"改一句再试：一句、{SLOT_MAX.get(slot, FLAVOR_MAX)} 字内"
                     "（英文旁白 120 字内）、不写故障与天气危害、不写怪物、不报状态名、不写方括号锚点；"
                     "船位/星位不写数字；异象要落在「对不上的记录」上；"
                     "英文地名一律威妥玛式（Wenchow／Chekiang），⛔ 不用拼音"),
                code=2,
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(set_text.strip() + "\n", encoding="utf-8")
        entry = set_text.strip()
    if as_json:
        print(json.dumps({
            "task_id": task_id, "slot": slot, "state": record.get("state"),
            "entry": entry, "stored": raw, "lang": lang,
            "path": str(path.relative_to(repo)),
            "prompt": atmosphere_prompt(record, directory, lang=lang, slot=slot),
        }, ensure_ascii=False, indent=2))
        return 0
    if prompt_only or set_text is None:
        if voice_mode() != "plain":
            section("日志纸", "atmosphere")
        print(atmosphere_prompt(record, directory, lang=lang, slot=slot))
        print()
    if entry:
        print(f"本卡现场写的一句：{entry}  [slot={slot} lang={lang}]")
    elif raw:
        print(f"本卡存过一句但没通过校验，已按固定池走：{raw}")
    return 0


def section(name, tag):
    """打印一段「—— 名字 [命令] ——」段头；plain 模式不加，免得给脚本输出添噪。

    ⛔ 必须 flush：日志走 stderr、段头走 stdout，两个流各自缓冲，不 flush 就会
    出现「日志先滚完、段头最后才冒出来」的错序（2026-11-25 实测踩到）。
    """
    if voice_mode() != "plain":
        print(f"—— {name} [{tag}] ——", flush=True)


def cthulhu_line(record, evidence, voice=None, directory=None):
    """按确定性掷骰决定这次要不要出一条「异象」；不出就返回 None。

    ⛔ 不读 clock、不读随机数：seed 只由任务标识与当前状态拼成，
    所以同一张卡在同一状态下永远同一个结果；状态或停因一变，才会重新掷。
    """
    mode = (os.environ.get("AURORA_CTHULHU") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    if state == "stuck":
        chance, pool = CTHULHU_CHANCE["stuck"], CTHULHU_STUCK
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        chance, pool = CTHULHU_CHANCE["mid"], CTHULHU_MID
    else:
        return None
    seed = "{}|{}|{}|cthulhu".format(
        record.get("id") or "", state, (evidence or {}).get("reason") or "")
    digest = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    roll = 0 if mode == "always" else digest % 1000
    if roll >= chance:
        return None
    custom = read_slot(directory, "anomaly")
    if custom:
        return custom
    pick = int(hashlib.sha256((seed + "|pick").encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return pool[pick]


def occurrence_record(record, evidence=None, directory=None):
    """异象／风物「出现记录」（A·#3，2026-11-27 加）：日期＋槽位＋触发状态。

    为什么要有：彩蛋是确定性掷骰，人看到一句「旁白」时想知道「这是抽中的，还是写死的」，
    以及「下次还会不会见」。这里把「当前状态下会不会出现、按什么条件」摆成一行。

    ⛔ 只读显示层：不进回执、不进 --json、不进 task.json、不参与裁决。
    ⛔ 不制造数据里没有的数：日期取 `updated_at`（没有就写不可考），概率取代码里的常量。
    """
    evidence = evidence or {}
    state = record.get("state", "pending")
    stamp = record.get("updated_at") or ""
    day = stamp[:10] if len(stamp) >= 10 else "不可考"
    out = []
    # 异象：只有 stuck 与中途四态会掷
    if state == "stuck":
        anomaly_chance = CTHULHU_CHANCE["stuck"]
        anomaly_on = cthulhu_line(record, evidence, directory=directory) is not None
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        anomaly_chance = CTHULHU_CHANCE["mid"]
        anomaly_on = cthulhu_line(record, evidence, directory=directory) is not None
    else:
        anomaly_chance = 0
        anomaly_on = False
    out.append({"slot": "anomaly", "day": day, "state": state,
                "chance_per_mille": anomaly_chance, "present": anomaly_on,
                "condition": "state=stuck 约 22%；中途四态约 4%；其余状态不掷"})
    # 风物：中途与靠泊会掷
    if state == "committed":
        flavor_chance = ATMOSPHERE_CHANCE["committed"]
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        flavor_chance = ATMOSPHERE_CHANCE["mid"]
    else:
        flavor_chance = 0
    flavor_on = atmosphere_line(record, evidence, directory=directory) is not None if flavor_chance else False
    out.append({"slot": "flavor", "day": day, "state": state,
                "chance_per_mille": flavor_chance, "present": flavor_on,
                "condition": "中途四态约 12%；committed 约 8%；搁浅不放（那时该出现的是异象）"})
    return out


def voice_mode(explicit=None):
    """nautical（默认）或 plain。`--voice` 优先，其次 AURORA_VOICE；⛔ 不认得的值按默认。"""
    mode = (explicit or os.environ.get("AURORA_VOICE") or "nautical").strip().lower()
    return "plain" if mode == "plain" else "nautical"


def nautical_block(record, evidence, resolved, delivery_records, voice=None, directory=None,
                   label="status"):
    """摘要下面那块「航海日志」：船位／星位／天光／受阻（按缘故分标签）／测深／信旗。

    status 与 run 靠岸都调用它；`label` 只改标题里的来源标记（[status]／[run]），
    内容一律只读 caller 已经算好的数字，不另算、不猜；plain 模式返回空列表。
    这块里出现的每个数字都能在上面的正经行里找到同一份，⛔ 不许这里多一个新数。
    """
    if voice_mode(voice) == "plain":
        return []
    state = record.get("state", "pending")
    place, lat, hail = NAUTICAL_STATE.get(state, (state, None, ""))
    era_key = era_for(record)
    era = ERA_BANDS[era_key]
    lines = ["", f"—— 航海日志 [{label}] ——"]
    # 每一行末尾的方括号是**真值锚点**：里面放的就是上面正经行里的那个字段，
    # 修辞看不懂时照它读即可。⛔ 锚点里不许出现正经行里没有的值。
    # 航海三行：agent 现场写的那句只替换「所见」那半句；⛔ 真值锚点仍由代码生成，agent 碰不到。
    place_text = (read_slot(directory, "place") if directory else None) or place
    star_text = (read_slot(directory, "star") if directory else None) or "北极星偏了一点，看着像在正北，先照它认向"
    if lat is not None:
        lines.append(f"船位  {lat:.1f}°N  {place_text}  [state={state} era={era['range']}]")
        lines.append(f"星位  {star_text}  [lat={lat:.1f}]")
    else:
        lines.append(f"船位  {place_text}  [state={state} era={era['range']}]")
    hour = time.localtime().tm_hour
    night = hour >= 19 or hour < 5
    lights = "夜航：雷达扫浮标，认左红右绿与尾灯" if night else "昼航：雷达＋目视，认浮标、山头叠标与浑水线"
    if era_key == "qing_late":
        lights = ("夜航：认灯浮与号灯，水砣探深，罗经不离眼" if night
                  else "昼航：目视叠标与岸线，手抛水砣探深")
    elif era_key in ("republic_early", "republic_late"):
        lights = ("夜航：认灯浮与尾灯，测深仪不离手" if night
                  else "昼航：目视浮标与山头叠标，测深仪每隔一阵打一次")
    elif era_key == "postwar":
        lights = ("夜航：雷达扫浮标，认左红右绿与尾灯" if night
                  else "昼航：雷达＋目视，认浮标、山头叠标与浑水线")
    else:
        lights = ("夜航：雷达＋GPS，浮标与尾灯照旧看一眼" if night
                  else "昼航：雷达＋GPS，浮标与叠标照旧看一眼")
    # agent 现场写的天光只替换描述半句；⛔ [night/day] 锚点来自时钟，不让它改。
    light_text = (read_slot(directory, "light") if directory else None) or lights
    lines.append(f"天光  {light_text}  [{'night' if night else 'day'} era={era['range']}]")
    aside = atmosphere_line(record, evidence, voice=voice, directory=directory)
    if aside:
        text, lang = aside
        lines.append(f"旁白  {text}  [{'atmosphere.en' if lang == 'en' else 'atmosphere'}]")
    if hail:
        lines.append(f"呼号  {hail}  [hail]")
        # 呼号回声（1.32.x）：真值行照旧由状态机出；agent 另写一句听来的回声，⛔ 两个来源分锚点。
        echo = (read_slot(directory, "hail_echo") if directory else None)
        if echo:
            lines.append(f"呼号回声  {echo}  [hail_echo]")
    if state == "stuck":
        reason = evidence.get("reason") or "unknown"
        # 标签与缘故同画面（1.33.1）：候着就是候潮，别写成触礁（[reason=…] 真值锚点不变）。
        hazard_label = NAUTICAL_HAZARD_LABEL.get(reason, NAUTICAL_HAZARD_LABEL_FALLBACK)
        lines.append(hazard_label + "  " + NAUTICAL_HAZARD.get(reason, NAUTICAL_UNKNOWN)
                     + f"  [reason={reason}]")
        if evidence.get("blocking_stage"):
            lines.append(f"停点  {evidence['blocking_stage']}  [stage={evidence['blocking_stage']}]")
    oddity = cthulhu_line(record, evidence, voice=voice, directory=directory)
    if oddity:
        lines.append(f"异象  {oddity}  [anomaly]")
    if resolved:
        failed = [name for name, entry in resolved.items() if entry.get("last_fail")]
        depth = f"来源账  {len(resolved)} 个来源已推进"
        depth += f"，{len(failed)} 个待重试（{', '.join(sorted(failed))}）" if failed else "，0 个待重试"
        lines.append(depth + f"  [sources={len(resolved)} stale={len(failed)}]")
    if delivery_records:
        counts = {status: sum(1 for item in delivery_records if item.get("status") == status)
                  for status in DELIVERY_STATUSES}
        pending = counts.get("maybe", 0)
        flag = f"投递账  已确认 {counts.get('confirmed', 0)}，未发 {counts.get('not_sent', 0)}"
        flag += f"；{pending} 条状态待核（调用者报告，未独立核实）" if pending else "；无待核"
        lines.append(flag + (f"  [confirmed={counts.get('confirmed', 0)} maybe={pending} "
                             f"not_sent={counts.get('not_sent', 0)}]"))
    return lines


def voyage_history(repo, task_id):
    """从 loop 历史现算这张卡「航过没有」（D2，2026-11-27 加）。

    为什么需要：`pending` 有两种读法——「从来没过水」与「跑过但被重置回 pending」。
    后者就是 D1 那个病灶留下的痕迹（state 被抹、loop 历史却还在）。人看列表时
    两种都只写 pending，分不清该不该重发。

    ⛔ 只读派生：不新增真值字段、不回写 task.json、不进 ready 合取、不参与裁决。
    数据源只两处：`loop.jsonl` 与 `events.jsonl`（都是既有账本）。
    """
    directory = Path(repo) / DEFAULT_STORE / "tasks" / str(task_id)
    rounds = 0
    last_stop = None
    loop_jsonl = directory / "loop.jsonl"
    if loop_jsonl.exists():
        try:
            for line in loop_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                event = rec.get("event")
                if event == "attempt":
                    rounds += 1
                elif event == "stop":
                    last_stop = rec.get("reason") or last_stop
                elif event == "result":
                    last_stop = "state=" + str(rec.get("state") or "")
        except OSError:
            pass
    if rounds == 0:
        events_jsonl = directory / "events.jsonl"
        if events_jsonl.exists():
            try:
                for line in events_jsonl.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(ev, dict) and ev.get("kind") == "exit":
                        rounds += 1
                        name = str(ev.get("name") or "")
                        if name.startswith("state="):
                            last_stop = name
            except OSError:
                pass
    return {"sailed": rounds > 0, "rounds": rounds, "last_stop": last_stop}


def worktree_registry(repo):
    """`git worktree list --porcelain` 的登记条目（B5，2026-11-27 加）。⛔ 只读。

    返回 [{"path": ..., "branch": ..., "exists": bool}]，只含 `.aurora/worktrees/` 下的。
    """
    result = run_git(repo, "worktree", "list", "--porcelain")
    if result.returncode != 0:
        return []
    entries = []
    current = {}
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            if current.get("path"):
                entries.append(current)
            current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            current["branch"] = line[len("branch "):].strip()
    if current.get("path"):
        entries.append(current)
    marker = "/" + DEFAULT_STORE + "/worktrees/"
    out = []
    for item in entries:
        path = item.get("path") or ""
        if marker not in path.replace(os.sep, "/"):
            continue
        out.append({"path": path, "branch": item.get("branch") or "",
                    "exists": Path(path).exists()})
    return out


def orphan_worktrees(repo):
    """登记在册但路径已不存在的 worktree 条目（B5 第一步，⛔ 只列不 prune）。"""
    return [item for item in worktree_registry(repo) if not item["exists"]]


def worktree_count(repo):
    """盘上实际存在的 worktree 目录数（⛔ 从盘上现算，不另存计数当真相）。"""
    root = repo / DEFAULT_STORE / "worktrees"
    if not root.is_dir():
        return 0
    return sum(1 for item in root.iterdir() if item.is_dir())


# 体量闸阈值（B2，2026-11-27 加）：只提示，⛔ 不自动删。
WORKTREE_COUNT_WARN = 8
STORE_SIZE_WARN_BYTES = 2 * 1024 * 1024 * 1024


def store_threshold_hint(repo, _memo=None):
    """体量超阈值时给一行红字提示 + 可直接复制的下一步命令（B2）。

    ⛔ 只提示：本件不删任何东西，跑不跑由人定。
    返回提示行列表（未超阈值为空）。
    `_memo` 透传给 `store_size`：同一次 `status` 里占用行与阈值判共用一趟扫描。
    """
    lines = []
    count = worktree_count(repo)
    size = store_size(repo, _memo)
    if count > WORKTREE_COUNT_WARN:
        lines.append("⚠️ worktree {} 个（阈值 {}）——先干跑看哪些可收：`aurora clean --all-clean --dry-run`"
                     .format(count, WORKTREE_COUNT_WARN))
    if size > STORE_SIZE_WARN_BYTES:
        lines.append("⚠️ .aurora 占用 {}（阈值 {}）——先干跑看哪些可收：`aurora clean --all-clean --dry-run`"
                     .format(human_size(size), human_size(STORE_SIZE_WARN_BYTES)))
    return lines


def quiet_first_screen(repo, records):
    """`--quiet` 首屏：1 行状态 + ≤3 个下一步选项（A·B5，2026-11-27 加）。

    为什么要有：首次接入时 `status` 一屏几十行，人看不出「我现在该敲什么」。
    细节不删，只是搬进 `.aurora/FIRST_RUN.md`；首屏只留能直接粘的命令。
    ⛔ 不改任何真值：只读 task.json，不写回。
    """
    counts = {}
    for record in records:
        state = record.get("state", "pending")
        counts[state] = counts.get(state, 0) + 1
    parts = ["{} {}".format(state, n) for state, n in sorted(counts.items())]
    print("{} 张卡：{}".format(len(records), "，".join(parts)) if parts else "0 张卡")
    options = []
    if counts.get("pending"):
        options.append("发船：`aurora run --task <id>`（或 `aurora preflight` 先看这一批）")
    if counts.get("stuck"):
        options.append("看停因：`aurora status --task <id>`（停住的卡）")
    if counts.get("ready_to_commit"):
        options.append("签字：`aurora commit --task <id> --yes`（必须在交互终端）")
    if not options:
        options.append("看详情：`aurora status`（不加 --quiet）")
    options.append("体检：`aurora doctor`（哪里没接好 + 怎么修）")
    for item in options[:3]:
        print("  · " + item)
    print("细节：.aurora/FIRST_RUN.md")
    return 0


def status_all(repo, as_json=False, stale_days=7, portable=False, voice=None, quiet=False):
    """列出所有卡的一行摘要（2026-11-24 加，Mac/Linux 体验批）。

    以前 `status` 必须给 `--task`，人想知道「我这儿有几张卡、各跑到哪了」得先 `ls` 目录
    再一张张查。现在不给 `--task` 就列全部，一行一张。
    """
    tasks_root = repo / DEFAULT_STORE / "tasks"
    if not tasks_root.exists():
        raise AuroraError(
            "还没有任何卡",
            fix="先跑 `init --file <你的卡集.json>`；想先看流程用 `init --file tasks.example.json`",
        )
    # 一次 `status` 只扫一趟 `.aurora`（aurora-perf-p1）：占用行与阈值判共用这份记忆。
    # ⛔ 不跨进程：出函数即丢，所以不构成第二个真值源。
    _size_memo = {}
    records = []
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists():
            continue
        try:
            records.append(read_json(record_path))
        except (json.JSONDecodeError, OSError):
            continue  # 坏文件跳过，⛔ 不因一张坏卡挡住整张列表
    if as_json:
        payload = {"tasks": records, "store_size_bytes": store_size(repo, _size_memo)}
        # 已航／未航派生（D2）：独立只读键，⛔ 不混入 state／evidence。
        payload["voyage_history"] = {
            str(record.get("id")): voyage_history(repo, record.get("id"))
            for record in records if record.get("state") == "pending"
        }
        if portable:
            payload["portability"] = portability_audit(repo)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if portable:
        findings = portability_audit(repo)
        if not findings:
            print("可移植性  0 处绝对路径（卡集能跟着仓库一起搬）")
        else:
            print(f"可移植性  {len(findings)} 处绝对路径（搬走前先改相对路径）")
            for item in findings:
                owner = f"卡 {item['task_id']} · " if item["task_id"] else ""
                print(f"  {owner}{item['file']} · {item['field']}：{item['value'][:60]}")
        if not records:
            return 0
        print()
    if not records:
        print("还没有任何卡（.aurora/tasks/ 是空的）")
        return 0
    # --quiet 首屏（A·B5）：1 行状态 + ≤3 个下一步选项，细节进 FIRST_RUN.md。
    # ⛔ --json 时无条件安静（上面已经 return），这里只管人读视图。
    if quiet:
        return quiet_first_screen(repo, records)
    if voice_mode(voice) != "plain":
        stuck_count = sum(1 for record in records if record.get("state") == "stuck")
        print("—— 航海日志 [status] ——")
        # 汇总也别替所有停住的船扣一顶「触礁」帽子（1.33.1）：有的在候潮、有的缺煤、有的候裁。
        print("{:d} 张卡散在瓯江口—长江口（28.0°N—31.2°N）".format(len(records))
              + ("，{:d} 张抛锚待援".format(stuck_count) if stuck_count else "，没有船抛锚"))
    else:
        print(f"{len(records)} 张卡")
    groups = {}
    for record in records:
        state = record.get("state", "pending")
        evidence = record.get("evidence") or {}
        label = (record.get("id") if voice_mode(voice) == "plain"
                 else task_label(tasks_root / str(record.get("id")), record.get("id"),
                                 code=record.get("voyage_code")))
        line = f"  {label:<46} {state}"
        if state == "stuck":
            reason = evidence.get("reason") or "unknown"
            blocking = evidence.get("blocking_stage")
            line += f"  ({reason}" + (f" @ {blocking}" if blocking else "") + ")"
        # 已航／未航派生标记（D2，2026-11-27 加）：`pending` 有两种读法——从没过水，
        # 还是跑过但被重置回 pending（D1 病灶的痕迹）。⛔ 只进只读显示，
        # 不回写 task.json、不进 ready 合取、不参与裁决。
        if state == "pending":
            hist = voyage_history(repo, record.get("id"))
            if hist["sailed"]:
                line += "  · 已航 {} 轮".format(hist["rounds"])
                if hist["last_stop"]:
                    line += "·末停 {}".format(hist["last_stop"])
            else:
                line += "  · 未航"
        attempts = evidence.get("attempts") or []
        if attempts:
            line += f"  {len(attempts)} 轮"
        # 陈旧提示（A4）：卡完事没人管、或停着没人看，最容易被忘。⛔ 只提示，不劝人做什么。
        if stale_days and state in {"ready_to_commit", "stuck"}:
            days = age_days(record.get("updated_at"))
            if days is not None and days >= stale_days:
                line += f"  · 陈旧 {int(days)} 天没动"
        if record.get("resource_group"):
            groups.setdefault(record["resource_group"], []).append(record.get("id"))
        print(line)
    # 同组活卡（A2 的一半）：`run` 里还会在预检后打一次带锁探测的警告。
    for group, ids in groups.items():
        if len(ids) > 1:
            print(f"  · resource_group={group} 有 {len(ids)} 张卡（{', '.join(ids)}）——同组不并发，别一起 run")
    print(f"\n看某一张：status --task <id>    详情：.aurora/tasks/<id>/evidence/result.md")
    print(f"占用  .aurora {human_size(store_size(repo, _size_memo))}（clean 只回收 worktree，⛔ 不删 evidence）")
    # 体量闸提示（B2）：只提示，⛔ 不自动删。
    for hint in store_threshold_hint(repo, _size_memo):
        print(hint)
    # 自动回收开关状态（B1b）：⛔ 不许做成隐式默认且无从查证。
    auto = autoclean_enabled(repo)
    print("回收  终态自动回收 {}{}".format(
        "开" if auto else "关",
        "" if auto else "（AURORA_NO_AUTOCLEAN=1 或 crew.json 的 autoclean:false）"))
    orphans = orphan_worktrees(repo)
    if orphans:
        print("⚠️ worktree 登记 {} 条路径已不在盘上——先看再清：`aurora clean --orphans`"
              .format(len(orphans)))
    return 0


def last_stuck_history(repo, task_id):
    """同卡上次 stuck 是几天前、停因是什么（A·#4，2026-11-27 加）。

    来源只用 loop 历史（`loop.jsonl` 的 `stop` 事件、`events.jsonl` 的 exit 事件），
    ⛔ 不改真值、⛔ 不写回 task.json。
    为什么要有：一张卡反复停在同一处时，人需要知道「这是新的，还是老毛病又犯了」。
    返回 {"days": 浮点或 None, "reason": str 或 None, "at": 时间戳或 None}。
    """
    directory = Path(repo) / DEFAULT_STORE / "tasks" / str(task_id)
    stops = []
    loop_jsonl = directory / "loop.jsonl"
    if loop_jsonl.exists():
        try:
            for line in loop_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("event") == "stop":
                    stops.append((rec.get("ts") or "", rec.get("reason") or "unknown"))
        except OSError:
            pass
    if not stops:
        events_jsonl = directory / "events.jsonl"
        if events_jsonl.exists():
            try:
                for line in events_jsonl.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(ev, dict) and ev.get("kind") == "exit" \
                            and str(ev.get("name") or "") == "state=stuck":
                        stops.append((ev.get("t") or "", ev.get("tail") or "unknown"))
            except OSError:
                pass
    if not stops:
        return {"days": None, "reason": None, "at": None}
    at, reason = stops[-1]
    return {"days": age_days(at), "reason": reason, "at": at or None}


def status(repo, task_id, as_json=False, voice=None):
    """看一张卡现在什么样（2026-11-24 改，DX 批）。

    以前这里就是把 `task.json` 原样 dump 出来——几十行字段，人想知道的三件事一件都没回答：
    跑到哪了、卡在哪、下一步敲什么。现在默认输出人读摘要，`--json` 才吐原始记录。
    """
    directory = task_dir(repo, task_id)
    path = directory / "task.json"
    if not path.exists():
        raise FileNotFoundError(
            f"task not initialized: {task_id}\n"
            f"  fix：这张卡还没 init 过。先跑 `init --file <你的卡集.json>`，"
            f"或 `status --task <id>` 前先确认 `.aurora/tasks.json` 里有这张卡。"
        )
    record = read_json(path)
    if as_json:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    state = record.get("state", "pending")
    evidence = record.get("evidence") or {}
    # 状态 → 一句话人话 + 下一步该敲什么。⛔ 不猜：没有对应动作的就明说「等」。
    NEXT_STEP = {
        "pending": ("还没开始", f"run --task {task_id}"),
        "planning": ("正在建 worktree", "等这一轮跑完（或看 loop.log）"),
        "implementing": ("正在跑实现器", "等这一轮跑完（或看 loop.log）"),
        "testing": ("正在跑构建与测试", "等这一轮跑完（或看 loop.log）"),
        "fixing": ("正在跑修复器（重试中）", "等这一轮跑完（或看 loop.log）"),
        "reviewing": ("正在跑评审", "等这一轮跑完（或看 loop.log）"),
        "ready_to_commit": ("跑完了，等你签字", f"commit --task {task_id} --yes（必须在交互终端）"),
        "committed": ("已提交", "clean --task " + task_id + " 收尾"),
        "cancelled": ("已取消", f"要重跑就 init 换卡集（⛔ 别改 task.json 的 state）"),
        "stuck": ("停住了，等人处理", None),  # 下面按停因细分
    }
    label, next_cmd = NEXT_STEP.get(state, (state, None))

    card_display = task_id if voice_mode(voice) == "plain" else task_label(directory, task_id)
    print(f"任务  {card_display}")
    # 船名与航次号（显示层仪式感）：⛔ --json／--voice plain 不打，task_id 仍是唯一主键。
    if voice_mode(voice) != "plain":
        code = voyage_code(directory)
        vessel = record.get("vessel") or vessel_name()
        print("执航  {} · 航次 {}".format(vessel, code) if code
              else "执航  {} · 航次号不可考（无建卡时间）".format(vessel))
    print(f"状态  {state}  —— {label}")
    if state == "ready_to_commit":
        for line in quarantine_notice(directory):
            print(line)

    if state == "stuck":
        reason = evidence.get("reason") or "unknown"
        blocking = evidence.get("blocking_stage")
        waiting = evidence.get("waiting_on")
        kind = evidence.get("resume_kind")
        print(f"停因  {reason}" + (f"（卡在 {blocking}）" if blocking else ""))
        # 同卡上次 stuck 回溯（A·#4）：只读，来源 loop 历史。⛔ 不改真值。
        hist = last_stuck_history(repo, task_id)
        if hist["days"] is not None:
            print("回溯  同卡上次 stuck 是 {:.1f} 天前，停因 {}".format(hist["days"], hist["reason"]))
        # 第九层补漏：判定者没跑要直说，⛔ 别让人对着 review=fail 去改产物。
        unavailable = evidence.get("review_unavailable") or []
        if unavailable:
            print(f"⚠️ 评审席没跑（{len(unavailable)} 席额度/鉴权不可用）——这是外部条件，")
            print("   不是产物不合格。去换席或等额度重置，⛔ 别改代码；改了也过不了。")
        if kind:
            print(f"分类  {kind}")
        if waiting:
            print(f"在等  {waiting}")
        # 停因 → 下一步。⛔ 不写「再试一次」这种空话，每条都要能直接敲。
        if reason == "preflight_refused":
            next_cmd = f"按 result.md 里的 refusals[].fix 补卡，然后 run --task {task_id}"
        elif reason == "attempts_exhausted":
            next_cmd = (f"看 evidence/result.md 与 attempts；改完卡后 run --task {task_id} --resume"
                        f"（标准改过它会自己重来）")
        elif reason == "cost_ceiling":
            next_cmd = f"提高 cost_ceiling 后 run --task {task_id} --resume"
        elif reason in {"violations", "tests_fail", "goal"}:
            next_cmd = f"看 evidence/result.md 定位；改完 run --task {task_id} --resume"
        elif reason in {"acceptance_vote", "reviews_vote"}:
            next_cmd = f"看 evidence/escalation.json 定夺；定完 run --task {task_id} --resume"
        else:
            next_cmd = f"看 evidence/ 与 loop.log；然后 run --task {task_id} --resume"

    # 进度与证据：只打人真正会看的几行，⛔ 不 dump 整个 attempts 数组。
    attempts = evidence.get("attempts") or []
    if attempts:
        last = attempts[-1]
        print(f"尝试  {len(attempts)} 轮，最后一轮 "
              f"build={last.get('build')} test={last.get('test')} "
              f"review={last.get('review')} goal={last.get('goal')}")
    goal = evidence.get("goal") or {}
    if goal.get("status"):
        print(f"目标  {goal['status']}")
    fp = evidence.get("fingerprint")
    if fp:
        print(f"指纹  {fp}")

    # 两张新账（2026-11-25 加，E 批）：游标答「读到哪」，投递答「发出去没有」。
    resolved = resolve_sources(record, directory)
    if resolved:
        failed = sorted(name for name, entry in resolved.items() if entry.get("last_fail"))
        print(f"游标    {len(resolved)} 个来源" + (f"；⚠️ 读不到：{', '.join(failed)}" if failed else ""))
        for name in sorted(resolved):
            entry = resolved[name]
            print(f"        {name}  cursor={entry.get('cursor') or '—'}  "
                  f"last_ok={entry.get('last_ok_at') or '—'}"
                  + (f"  ⚠️ last_fail={entry['last_fail']}" if entry.get("last_fail") else ""))
    records = effective_deliveries(read_delivery(directory))
    if records:
        counts = [sum(1 for item in records if item.get("status") == status) for status in DELIVERY_STATUSES]
        print("投递    confirmed={} maybe={} not_sent={}".format(*counts))
        pending = [item for item in records if item.get("status") == "maybe"]
        for item in pending[:5]:
            print(f"        ⚠️ 待核 {item.get('key')}（{item.get('at')}）")

    if next_cmd:
        print(f"下一步  {next_cmd}")
    # 交接（2026-11-24 加）：换 agent／换机器时，读到的第一样东西就是这条——卡在仓库里，不在宿主目录。
    print(f"交接    {DEFAULT_STORE}/tasks/{task_id}/（相对仓库，跟着仓走）"
          f"；换 agent 先读 status --json")
    print(f"详情  {directory / 'evidence' / 'result.md'}")
    for line in nautical_block(record, evidence, resolved, records, voice=voice,
                               directory=directory):
        print(line)
    return 0


# ── 执航号简报（2026-11-29 教师令）─────────────────────────────────────────
# 用户用自然语言沟通 agent 时，常用「船号＋航次号」（如 61128VF／荣新号）当调用
# 天明渡的入口。本组函数把这种说法解析成「哪张卡＋什么状态＋该干什么」，让任何
# 会话（含非宿主会话）一条命令接上上下文。
# ⛔ 判据只认唯一命中：解析出多张卡时不猜，列候选让人挑（「轻微重复」的航次号
#    在不同仓库同时存在是预期内的，跨仓解析不是本件的活）。

# 同小时第 27 张起序号为两位，如 61128VAA。保留原有六位数字引用的匹配范围。
_VOYAGE_REF_RE = re.compile(r"\b(\d{5}[A-Z]{1,3}|\d{6}[A-Z]{1,2})\b")
# 船号形状：以「号」结尾的短名（荣新号／dia-shadow 号／北辰 号），容忍中间空格。
_VESSEL_REF_RE = re.compile(r"([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z\-]{0,11}?)\s*号")


def parse_sailing_refs(text: str) -> dict:
    """从一句话里提取执航线索：{'voyages':[...], 'vessels':[...]}。

    去重保序；⛔ 不判真假——「61128VF 在哪」也命中，交给 resolve_sailing_refs 去对卡。
    """
    text = text or ""
    voyages: list = []
    for m in _VOYAGE_REF_RE.finditer(text):
        ref = m.group(1)
        if ref not in voyages:
            voyages.append(ref)
    vessels: list = []
    for m in _VESSEL_REF_RE.finditer(text):
        name = m.group(1).strip()
        # ⛔ 排除量词误命中：「一张卡」「这个号」这类不是船名——只收 ≥2 字符
        #    且不以常见指示词结尾的。宁漏勿错：漏了走卡 id 入口，错了会指错船。
        if len(name) >= 2 and name not in vessels and name not in (
                "这个", "那个", "一张", "几个", "哪条", "什么"):
            vessels.append(name)
    return {"voyages": voyages, "vessels": vessels}


def resolve_sailing_refs(repo: Path, refs: dict) -> list:
    """把船号/航次号对到仓库里的卡，返回 [{task_id, matched_by, record}, ...]。

    判据：
      - 航次号：对每张卡读固定 voyage_code；未固定的旧卡才按建卡时间计算。
      - 船号：对 task.vessel（建卡时写定的，不重抽）。
    同一 ref 命中多张卡 ⇒ 全部列出（不猜）；跨仓库的 ref 本件不管。
    """
    tasks_root = Path(repo) / DEFAULT_STORE / "tasks"
    if not tasks_root.exists():
        return []
    wanted_voyages = set(refs.get("voyages") or [])
    wanted_vessels = set(refs.get("vessels") or [])
    records = []
    for d in sorted(tasks_root.iterdir()):
        record_path = d / "task.json"
        if not d.is_dir() or not record_path.exists():
            continue
        try:
            record = read_json(record_path)
        except (OSError, ValueError):
            continue
        records.append((d, record))
    pinned_codes = {
        str(record.get("voyage_code") or "").strip()
        for _d, record in records if str(record.get("voyage_code") or "").strip()
    }
    out = []
    for d, record in records:
        matched_by = None
        pinned = str(record.get("voyage_code") or "").strip()
        code = pinned or voyage_code(d)
        # 旧卡推算号不得抢已固定卡的同号；有歧义就不拿它指航。
        if code and code in wanted_voyages and (pinned or code not in pinned_codes):
            matched_by = f"航次 {code}"
        if not matched_by:
            vessel = record.get("vessel") or ""
            for w in wanted_vessels:
                # 船号对短名：task.vessel 是「荣新 号」形短名，用户可能写「荣新号」
                if vessel.replace(" ", "") and w in vessel.replace(" ", ""):
                    matched_by = f"船号 {vessel}"
                    break
        if matched_by:
            out.append({"task_id": d.name, "matched_by": matched_by, "record": record})
    return out


def cmd_brief(repo: Path, args) -> int:
    """brief：执航号入口——把船号/航次号翻成一张卡的完整上下文简报。

    非宿主会话也能用：`aurora.py brief --ref 61128VF` 与宿主钩子注入的是同一条
    输出，上下文不分会话出身。多命中列候选不猜；零命中明说并给搜法。
    """
    text = (args.ref or "").strip()
    if not text:
        print("brief 要给 --ref（航次号／船号／卡 id，可混写多条）", file=sys.stderr)
        return 2
    # 卡 id 直查最便宜：与 status 的路径一致
    direct = None
    directory = repo / DEFAULT_STORE / "tasks" / text
    if directory.exists() and (directory / "task.json").exists():
        direct = text
    refs = parse_sailing_refs(text)
    hits = resolve_sailing_refs(repo, refs)
    if direct and not any(h["task_id"] == direct for h in hits):
        hits.insert(0, {"task_id": direct, "matched_by": f"卡 id {direct}",
                        "record": read_json(directory / "task.json")})
    if not hits:
        print(f"没有卡对得上「{text}」。")
        print("  可试：① 全量看卡 `aurora.py status`；② 航次号按首次建卡时间固定，"
              "旧卡未固定时按建卡时间推算——核对月份日；③ 跨仓库的卡要用那张仓的路径 --repo。")
        return 1
    if len(hits) > 1:
        print(f"「{text}」对上 {len(hits)} 张卡，⛔ 不猜——挑一条再问：")
        for h in hits:
            rec = h["record"]
            candidate = (h["task_id"] if getattr(args, "json", False)
                         else task_label(task_dir(repo, h["task_id"]), h["task_id"]))
            print("  · {}  [{}]  {}（{}）".format(
                candidate, rec.get("state") or "pending",
                h["matched_by"], (rec.get("vessel") or "?").strip()))
        return 2
    hit = hits[0]
    task_id = hit["task_id"]
    if getattr(args, "json", False):
        return status(repo, task_id, as_json=True)
    # 复用 status 的人读摘要（⛔ 不复制它的逻辑——状态语义只此一份）
    brief_label = task_label(task_dir(repo, task_id), task_id)
    print("── 执航简报 ── {}（{}）".format(brief_label, hit["matched_by"]))
    return status(repo, task_id,
                  voice=None if getattr(args, "voice", "nautical") == "nautical" else "plain")


def is_within(path, allowed_roots):
    """路径是否落在任一白名单根下（纯字符串前缀比，⛔ 不碰文件系统）。

    2026-11-28 补符号链接兜底：macOS 上 `/var` 是 `/private/var` 的符号链接，
    同一个文件可能以两种写法出现（`/var/x` 与 `/private/var/x`）。
    纯前缀比会把它们判成两个地方 ⇒ 明明在白名单内却报 `outside allowlist`。
    兜底：两种写法都试一次（⛔ 只做字符串替换，不调 realpath——那会引入 IO 与更多分支）。
    """
    def _norm(p):
        return p.replace(os.sep, "/")

    def _variants(p):
        p = _norm(p)
        yield p
        if p.startswith("/private/var/"):
            yield p[len("/private"):]
        elif p.startswith("/var/"):
            yield "/private" + p

    for root in allowed_roots:
        for r in _variants(root):
            r = r.rstrip("/")
            for p in _variants(path):
                if p == r or p.startswith(r + "/"):
                    return True
    return False


def _git_path_list(repo, command, *args):
    """Read Git pathnames verbatim, without quoting or text-mode newline conversion."""
    result = run_git(repo, command, "-z", *args, text=False)
    if result.returncode != 0:
        raise RuntimeError(os.fsdecode(result.stderr).strip())
    return [os.fsdecode(name) for name in result.stdout.split(b"\0") if name]


def _untracked_paths(repo):
    return _git_path_list(repo, "ls-files", "--others", "--exclude-standard")


def changed_paths(repo):
    # 清单列出改名的源和目标；人读 diff 仍按 Git 设置显示重命名。
    names = set(_git_path_list(repo, "diff", "--no-renames", "--name-only", "HEAD"))
    names.update(_git_path_list(repo, "diff", "--cached", "--no-renames", "--name-only"))
    names.update(_untracked_paths(repo))
    return sorted(names)


def _stage_changes(repo, paths):
    # 已经暂存的删除没有可再 add 的路径；其余只暂存验过且仍有工作区改动的文件。
    unstaged = set(_git_path_list(repo, "diff", "--name-only"))
    unstaged.update(_untracked_paths(repo))
    pending = [path for path in paths if path in unstaged]
    if pending:
        result = run_git(repo, "add", "--", *pending)
        if result.returncode != 0:
            raise RuntimeError(f"{repo}: {result.stderr.strip()}")


def _sparse_scope(task, root=None):
    """从 `allowed_paths`（＋ `skills[].path`）取稀疏检出的目录（B4，2026-11-27 加）。

    ⚠️ 2026-11-27 晚修订（原版在生产上等于没生效）：
      原版只取**顶层目录**，且遇到绝对路径直接 `continue`。而本库的卡几乎全写绝对路径
      （`~/<库>/skills/天明渡Aurora/scripts/aurora.py` 这种写法），于是 scope 恒为空、
      每条都退回全量。实测当刻：7 个 worktree 全是「not sparse」，每个 274–280 MB，
      `.aurora` 1.9 GB；而顶层目录只有 `skills` 一个（258 MB），就算折成相对也只省 22 MB。
    所以按两件事修行：
      ① 绝对路径先按仓库根折成相对；折不成的（仓外路径）才算「猜不到」跳过；
      ② 取**文件所在目录**而不是顶层目录。cone 模式本来就会带上各级父目录里的文件，
         所以 `skills/天明渡Aurora/scripts` 既保住了 SKILL.md／README（父目录文件），
         又把别的 skill 与 `_archive` 排除在外。实测天明渡自己只有 7.3 MB，280 MB → 数 MB。
    ⛔ 仍然不猜路径：只认卡上写的路径与其所在目录，外加卡声明的 skill 根（保守放大一档，
       因为 implement 常常要读同 skill 的 references／assets）。
    ⛔ 折不成就退回全量（由调用方处理），不硬撑。
    """
    roots = []
    root_real = None
    if root is not None:
        try:
            root_real = Path(root).resolve()
        except Exception:
            root_real = None

    def _rel_of(text):
        """把一条路径折成相对仓库根的 posix 路径；仓外或折不成返回 None。"""
        text = text.strip().replace("\\", "/")
        path = Path(text)
        if path.is_absolute():
            if root_real is None:
                return None
            try:
                return path.resolve().relative_to(root_real).as_posix()
            except Exception:
                return None
        relative = PurePosixPath(text).as_posix()
        return relative if relative != "." else None

    def _add(cand):
        if not cand or cand in (".", "..", "/"):
            return
        if cand not in roots:
            roots.append(cand)

    for raw in (task.get("allowed_paths") or []):
        if not isinstance(raw, str) or not raw.strip():
            continue
        rel = _rel_of(raw)
        if rel is None:
            continue
        if raw.strip().endswith("/") or Path(rel).suffix == "":
            _add(rel.rstrip("/"))          # 目录条目：原样收
        else:
            parent = str(PurePosixPath(rel).parent)
            _add("" if parent in (".", "") else parent)   # 文件条目：收它所在目录

    # 2026-12-01：天明渡自己的脚本目录**无条件**纳入 scope（实测只 7 MB 级）。
    # 理由：评审席／自检命令都指向 `skills/天明渡Aurora/scripts/*.py`；稀疏 worktree 里要是
    # 没有它，那些命令要么被 rebase 成不存在的路径原地 exit 2，要么验错棵树。
    try:
        _self_root = Path(__file__).resolve().parents[1]      # …/skills/天明渡Aurora
        _rel_self = _rel_of(str(_self_root))
        if _rel_self and root_real is not None and (_self_root / "scripts").is_dir():
            _add(_rel_self.rstrip("/"))
    except Exception:
        pass

    # 保守放大一档：卡上声明的 skill 根也进 scope（同 skill 的 references／assets 常被读到）。
    for item in (task.get("skills") or []):
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        rel = _rel_of(path)
        if rel is None:
            continue
        # 只要它确实是仓内目录（存在即收；⛔ 不存在的路径不猜）
        if root_real is not None and not (root_real / rel).is_dir():
            continue
        _add(rel.rstrip("/"))
    return roots


def create_worktree(repo, task_id, task=None, whole_repo=False):
    """开一个 worktree。

    稀疏检出（B4，2026-11-27 加）：默认 `--no-checkout` ＋ `sparse-checkout set --cone`，
    范围取该卡 `allowed_paths` 的顶层目录。实测参照：来雪亭那个 worktree 里目标 skill
    子树 56 MB，根级散文件仅 188 KB——大部分卡只动一两个子树，全量检出是在白花磁盘。

    两条硬约束：
      - **整仓开关**：卡要求读子树外文件（`implement_command` 等）时能退回全量 checkout，
        且该选择记进 `task.json` 可回读（`worktree_mode: "full"`／`"sparse"`）。
      - **猜不到就退回全量**：`allowed_paths` 取不出顶层目录（空、全是绝对路径）时
        不硬撑稀疏，直接全量并记明原因。
    ⛔ 不改 worktree 路径与分支命名——回收逻辑（clean_task）靠它们。
    """
    parent = run_git(repo, "rev-parse", "--show-toplevel")
    if parent.returncode != 0:
        raise RuntimeError("repository root is not a git worktree")
    root = Path(parent.stdout.strip())
    worktree = root / ".aurora" / "worktrees" / task_id
    branch = f"aurora/{task_id}"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    if worktree.exists():
        raise RuntimeError(f"worktree already exists: {worktree}")
    scope = [] if whole_repo else _sparse_scope(task or {}, root)
    mode = "sparse" if scope else "full"
    lock = repo_lock(root)
    try:
        if mode == "sparse":
            result = run_git(repo, "worktree", "add", "--no-checkout", "-b", branch,
                             str(worktree), "HEAD")
            if result.returncode == 0:
                sparse = run_git(worktree, "sparse-checkout", "set", "--cone", *scope)
                # ⛔ `--no-checkout` 之后**必须**再 checkout 一次：只设 sparse 规则不填工作区，
                # 实测（2026-11-27）`git status` 会把整棵树报成 D（已删除）——
                # 那样 worktree_dirty_files 永远非空，脏保护会永久卡住回收。
                if sparse.returncode == 0:
                    sparse = run_git(worktree, "checkout")
                if sparse.returncode != 0:
                    # 稀疏没设上就退回全量：⛔ 不把一个空 worktree 当成功交出去。
                    run_git(repo, "worktree", "remove", "--force", str(worktree))
                    run_git(repo, "branch", "-D", branch)
                    result = run_git(repo, "worktree", "add", "-b", branch, str(worktree), "HEAD")
                    mode = "full"
                    scope = []
        else:
            result = run_git(repo, "worktree", "add", "-b", branch, str(worktree), "HEAD")
    finally:
        release_lock(lock)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return worktree, branch, mode, scope


def backup_dirty_worktree(worktree: Path, task_dir: Path) -> Optional[Path]:
    """rework 前把 worktree 的未提交改动整体拷走，返回备份目录（无改动则 None）。

    2026-11-26 事故：`--rework` 用 `git worktree remove --force` 丢掉旧 worktree，而宿主实现模式
    （implementer: host）下新写的文件**还没 commit**，一并消失——P0-3 的语料脚本与 JSON 就这么没了一遍，
    只能从溯写和 /tmp 中间件重建。备份很便宜，丢一次很贵：删之前先拷，并在日志里点名备份位置。
    """
    import shutil
    worktree = Path(worktree)
    if not worktree.is_dir():
        return None
    try:
        status = subprocess.run(['git', '-C', str(worktree), 'status', '--porcelain'],
                                capture_output=True, text=True, timeout=30)
    except Exception:
        status = None
    if status is None or status.returncode != 0 or not status.stdout.strip():
        return None
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S')
    dest = Path(task_dir) / 'evidence' / f'rework-backup-{stamp}'
    try:
        shutil.copytree(worktree, dest, ignore=shutil.ignore_patterns('.git'), symlinks=True)
        dirty = len(status.stdout.strip().splitlines())
        log(task_dir, f'⛔ rework 将删除未提交改动 {dirty} 处，已先备份到 {dest}')
        return dest
    except Exception as e:  # 备份失败不许静默，但也不拦着人做他明确要求的 rework
        log(task_dir, f'! rework 前备份失败（{e}）：未提交改动会丢，请先自己 commit')
        return None


def repo_lock(repo):
    """跨进程短锁，只保护 git 自己（worktree add/remove、branch -D）。

    并行航次时 worktree 目录各自独立，但 `.git/worktrees` 与 refs 是共享的；
    这把锁只在 git 那几百毫秒里持有，⛔ 不在跑命令时持有。
    """
    store = repo / DEFAULT_STORE
    store.mkdir(parents=True, exist_ok=True)
    return filelock.open_locked(store / "git.lock", blocking=True)


def release_lock(handle):
    filelock.release(handle)


def _python_c_payload(command):
    """取出 `python -c '<代码>'` 里的代码；取不出返回 None（⛔ 不猜、⛔ 不执行命令）。"""
    if not command:
        return None
    try:
        tokens = shlex.split(str(command), posix=True)
    except ValueError:
        return None
    for idx, token in enumerate(tokens):
        if os.path.basename(token).startswith("python") and idx + 1 < len(tokens) \
                and tokens[idx + 1] == "-c" and idx + 2 < len(tokens):
            return tokens[idx + 2]
    return None


def card_command_syntax_issues(task):
    """卡内命令的 python 代码编不过 ⇒ 返回 [(字段, 错误)]。

    只编译、不执行：`compile()` 不产生任何副作用。取不出代码形态的命令一律跳过，
    所以这条闸的覆盖范围写在脸上——它管不了 heredoc、管不了 `sh -c` 拼出来的东西。
    """
    fields = [f for f in ("implement_command", "fix_command", "build_command", "test_command",
                          "goal_check", "feedback_command") if task.get(f)]
    for name in ("review_commands", "panel_commands"):
        if task.get(name):
            fields.extend(f"{name}[{i}]" for i, _ in enumerate(task.get(name) or [], 1))
    issues = []
    for field in fields:
        raw = task.get(field.split("[")[0])
        command = raw[int(field[field.index("[") + 1:-1]) - 1] if field.endswith("]") else raw
        payload = _python_c_payload(command)
        if payload is None:
            continue
        try:
            compile(payload, f"<card:{field}>", "exec")
        except SyntaxError as exc:
            issues.append((field, f"{exc.msg}（第 {exc.lineno} 行）"))
    return issues


# ── 快道分级（2026-11-29 教师令「全批，适当激进」；四方会诊收敛版）──────────
# 站 B：低风险卡 test 先跑 smoke 子集就放行，全量 test 后台补跑；红线区永不快道。
# ⚠️ 教师明令「适当激进」——快道只改「测哪些子集」，⛔ 不改「要不要放行」的判据链：
#    smoke 红了照旧判本轮红、照旧重试；放行走的是原有 ready 合取，只是拿 smoke 代 test。
# 红线（qwen3.8／nemotron 共识）：公共接口／Schema／构建与 CI 配置／安全路径，无论多小都全量。
FAST_LANE_BLACKLIST = (
    "ci/", ".github/", "dockerfile", "docker-compose", "Makefile", "CMakeLists.txt",
    "package.json", "go.mod", "cargo.toml", "pyproject.toml", "requirements",
    "schema", "migration", "alembic", ".sql", "security", "auth", "secret", "credential",
    "build_command", "test_command",
)
FAST_LANE_PATH_HINT = (".md", "docs/", "doc/", "examples/", "example/", "README", "CHANGELOG")
FAST_LANE_MAX_LINES = 30
FAST_LANE_MAX_FILES = 3


def fast_lane_assess(task, changes):
    """机器判定一张卡能否走快道。返回 (ok, reason, signals)。

    ⚠️ 不靠卡上 `risk: low` 一句嘴说——分级由脚本按改动实据判。卡可写 `risk: low`
    表达「我想试快道」，但脚本另判，任一信号缺失或撞红线即升全量。
    这是四方共识里「取交集、任一缺失升全量」的落地。
    """
    if str(task.get("risk") or "high").lower() != "low":
        return False, "risk 未显式声明 low", {"risk": "high"}
    if task.get("smoke_command"):
        signals = {"risk": "low", "has_smoke": True}
    else:
        return False, "无 smoke_command：没有快道可跑的子集", {"risk": "low", "has_smoke": False}
    if not changes:
        return False, "改动为空，无从分级", {"has_smoke": True, "changes": 0}
    reasons = []
    hit_blacklist = []
    outside_hint = []
    for path in changes:
        low = str(path).lower()
        if any(b.lower() in low for b in FAST_LANE_BLACKLIST):
            hit_blacklist.append(path)
        if not any(h.lower() in low for h in FAST_LANE_PATH_HINT):
            outside_hint.append(path)
    signals = {"risk": "low", "has_smoke": True, "files": len(changes),
               "blacklist": hit_blacklist, "outside_hint": outside_hint}
    if hit_blacklist:
        return False, "撞红线路径（%s）⇒ 无论多小都全量" % ", ".join(hit_blacklist[:3]), signals
    if outside_hint:
        return False, "有改动不在低风险路径白名单（%s）" % ", ".join(outside_hint[:3]), signals
    if len(changes) > FAST_LANE_MAX_FILES:
        return False, "改动文件 %d 个 > %d" % (len(changes), FAST_LANE_MAX_FILES), signals
    return True, "低风险交集全过：白名单内、无红线、≤%d 文件、有 smoke" % FAST_LANE_MAX_FILES, signals


def paths_outside_repo(repo, paths):
    """返回落在 repo 之外的绝对路径（相对路径一律算在内：它们按约定指仓内）。"""
    root = os.path.realpath(str(repo))
    outside = []
    for item in paths or []:
        text = str(item or "").strip()
        if not text or not os.path.isabs(os.path.expanduser(text)):
            continue
        real = os.path.realpath(os.path.expanduser(text))
        if real != root and not real.startswith(root + os.sep):
            outside.append(text)
    return outside


def task_with_default_roles(task, repo=None):
    """仅供解析／预检的卡：角色空缺由全局默认补齐，原卡不被修改。

    写卡默认只描述工作与验收；只有用户明确要求本卡使用某席时，
    才写 implement_command、review_commands、sailor_model 或 crew 等覆盖字段。
    """
    if repo is None:
        return dict(task)
    effective = dict(task)
    try:
        default_crew = crew.load(repo)
        if default_crew:
            merged, _overridden, _is_card = crew.merge_card_crew(default_crew, task)
            crew.apply_to_task(merged, effective)
    except (OSError, ValueError, TypeError, AttributeError):
        # 配置读取失败仍由原预检报缺项；⛔ 不虚构角色、⛔ 把异常写成可用。
        pass
    return effective


# 验收里出现的绝对路径（1.32.x）：只认「至少两段」的路径，且排除系统目录。
# ⛔ 不从自由文本里猜文件名：这条只用来发现「落点不在自家 allowed_paths 里」。
_ABS_PATH_RE = re.compile(r"(?<![\w.])(/[\w.\-]+(?:/[\w.\-]+)+)")


HOLD_FILE = "hold.json"


def hold_path(repo):
    return Path(repo) / DEFAULT_STORE / HOLD_FILE


def read_hold(repo):
    """临时停航簿：`{holds: [{scope, reason, by, at, until}]}`。

    为什么要有这一层（2026-12-01 教师令）：卡上的 state 是「这张卡走到哪」，
    停航是「这一族卡现在别发」——两件事，⛔ 不拿改 state 冒充停航
    （改了 state 就丢了航次的可恢复性，解禁时也没处还原）。
    """
    path = hold_path(repo)
    try:
        body = read_json(path)
    except (OSError, ValueError):
        return {"holds": []}
    holds = body.get("holds") if isinstance(body, dict) else None
    return {"holds": [item for item in (holds or []) if isinstance(item, dict)]}


def write_hold(repo, body):
    path = hold_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _hold_probe_text(task):
    parts = []
    for key in ("allowed_paths", "skills"):
        value = task.get(key)
        if isinstance(value, list):
            parts.extend(json.dumps(item, ensure_ascii=False) if isinstance(item, dict) else str(item)
                         for item in value)
        elif value:
            parts.append(str(value))
    return " ".join(parts)


def hold_for(task, hold=None, repo=None, now=None):
    """这张卡是否在停航里；命中返回那条 hold 记录，否则 None。"""
    body = hold if hold is not None else read_hold(repo)
    stamps = time.time() if now is None else now
    probe = _hold_probe_text(task)
    for item in body.get("holds") or []:
        until = item.get("until")
        if isinstance(until, (int, float)) and until and until < stamps:
            continue  # 到点自动解禁，⛔ 不靠人去记着撤
        scope = str(item.get("scope") or "")
        if scope.startswith("task:") and scope[5:] == str(task.get("id")):
            return item
        if scope.startswith("skill:"):
            name = scope[6:].strip()
            if name and name in probe:
                return item
    return None


def preflight_refusals(task, repo=None):
    """甲批（2026-11-23 加）：在花钱之前就拒掉「按真值表永远不可能 ready」的卡。

    这些缺项以前都在实现+测试跑完之后才被发现（`goal` 无症状缺 `goal_check` 要等到 review 之后、
    `review_commands` 为空要到 `reviews_pass` 计算时），等于先付一整轮模型钱再告诉人「这卡不行」。
    这里只拒**确定性**缺项，⛔ 不猜实现难不难、⛔ 不预判 build/test 会不会失败。
    返回 (blocking, warnings)。

    放宽（2026-11-23 晚）：`goal` 缺 `goal_check` 从阻断降为警告——goal 本来就不进裁决，
    缺验证手段不该让整张卡在夜间报废；`approval_policy=none` 是显式豁免，不再要求 review_commands。
    """
    task = task_with_default_roles(task, repo)
    blocking, warnings = [], []
    # 临时停航（2026-12-01）：命中就拒发，并说清用哪条解的禁。
    _hold = hold_for(task, repo=repo) if repo else None
    if _hold:
        blocking.append({"code": "sailing_hold",
                         "detail": "停航中：{}（{}）".format(
                             _hold.get("reason") or "未写理由", _hold.get("scope")),
                         "fix": "解禁：aurora.py hold --release --scope {} ；或等 until 到点".format(
                             _hold.get("scope"))})
    if not task.get("implement_command") and task.get("implementer") != "host":
        blocking.append({"code": "adapter_missing", "detail": "没有 implement_command",
                         "fix": '补 implement_command，例如 --implement "你的实现器命令"；'
                                '或声明 "implementer": "host" 由宿主（人/主 agent）代实现'})
    if not task.get("build_command") or not task.get("test_command"):
        blocking.append({"code": "acceptance_commands_missing", "detail": "缺 build_command 或 test_command",
                         "fix": '补两条可运行命令：--build "npm run build" --test "npm test"'})
    review_commands = task.get("review_commands") or []
    if task.get("approval_policy") == "none":
        # 显式豁免：卡上声明「这活不需要独立评审」，退化为单模型连续尝试。
        # ⛔ 不是偷偷跳过——回执记 review_waived，commit 仍要人工签字。
        if review_commands:
            warnings.append({"code": "reviews_ignored",
                             "detail": "approval_policy=none，卡上的 review_commands 不会被执行"})
    elif task.get("approval_policy") == "majority":
        reviewer_ids = task.get("reviewer_ids") or []
        if (not 2 <= len(review_commands) <= 3
                or len(reviewer_ids) != len(review_commands)
                or len(set(reviewer_ids)) != len(reviewer_ids)
                or len(set(review_commands)) != len(review_commands)):
            blocking.append({"code": "review_quorum_invalid",
                             "detail": "majority approval requires 2–3 distinct review commands and matching unique reviewer_ids",
                             "fix": "给 2–3 条不同的 review_commands，并让 reviewer_ids 与之一一对应且不重复"})
    elif not review_commands:
        blocking.append({"code": "reviews_never_pass",
                         "detail": "review_commands 为空 ⇒ reviews_pass 恒为 False ⇒ ready 合取永不成立",
                         "fix": '至少给一条评审命令，末行输出 {"reviewer_id": "...", "verdict": "pass|fail|abstain"}；'
                                '确实不需要评审就写 approval_policy: "none"'})
    # 评审席能力闸（2026-11-25 加，本次真实航班事故）：
    # 卡上自带 review_commands 时，以前**无条件放行**——不问那条命令有没有能力判。
    # 事故形态：卡上硬编码 `<exe> run ... --mode ask`，ask 模式没有读文件/跑命令的工具，
    # 评审席诚实地说「我看不到，不能判」，进程退出码仍是 0，legacy_all 记成 pass。
    # 于是「它明确判了 fail」与「它判了 pass」在回执上完全一样。
    # ⛔ 这条闸只查**确定性**的错：命令被放进一个明确没有工具的档位。不预判它会不会判对。
    if review_commands and task.get("approval_policy") != "none":
        for idx, command in enumerate(review_commands, 1):
            cap = crew.probe_review_capability(command)
            if not cap.get("ok"):
                blocking.append({
                    "code": "reviewer_capability_missing",
                    "detail": f"第 {idx} 条评审命令没有判的能力：{cap.get('reason')}",
                    "fix": ("快照型评审命令加 `--mode agents`（⛔ 不是 ask）；"
                            "本地脚本评审不受此限。改完再发船——"
                            "否则它说「看不到不能判」时退出码 0 会被读成通过。"),
                })
    if task.get("goal") and not task.get("goal_check"):
        warnings.append({"code": "goal_without_check",
                         "detail": "声明了 goal 但没给 goal_check ⇒ 按 ignored_no_check 处理（goal 不进裁决，不阻断）",
                         "fix": '想让它真起作用就补 goal_check；否则删掉 goal 更诚实'})
    # 慢脑配短超时（2026-11-26 加，本次真实事故）：慢档每回合约 2 分钟，
    # 读几轮文件就把 timeout_seconds=1800 花完、零落盘（两次 run 实测）。
    # 这不是「实现失败」，是卡给的时间不够；不阻断（有些卡确实 30 分钟够），只警告。
    if task.get("implementer") != "host" and task.get("implement_command"):
        try:
            budget = int(task.get("timeout_seconds") or 0)
        except (TypeError, ValueError):
            budget = 0
        if 0 < budget < 3600:
            warnings.append({"code": "slow_brain_timeout",
                             "detail": f"实现器是外部慢脑（每回合约 2 分钟），timeout_seconds={budget}s 偏短："
                                       f"实测 1800s 跑不完一个改文件的任务",
                             "fix": "把 timeout_seconds 提到 5400 以上，或声明 implementer: host 由宿主代实现"})
    # 豆包 GUI 席的起手前提（2026-11-28 实测，三次复现）：`cli-anything-doubao ask` 起手要点侧栏
    # 「新工作任务」回首页；App 不在「工作」首页时它**不会自己导航**，直接 `EXIT=2`。这不是席位坏了，
    # 也不是档位问题，只能靠接管（人切过去或宿主点一次）⇒ 只警告，不拦，但必须在花钱之前说清。
    _cmd = str(task.get("implement_command") or "")
    if "cli-anything-doubao" in _cmd:
        warnings.append({"code": "doubao_gui_needs_home",
                         "detail": "实现器走豆包 GUI 通道：起手要求 App 已停在「工作」首页，否则 CLI 找不到"
                                   "「新工作任务」入口、直接 EXIT=2（它不会自己开新会话）",
                         "fix": "发船前把豆包 App 切到「工作」首页并保持不动；用户正占着窗口时用 "
                                "general_computer_use 接管点一次「新工作任务」（会被 USER_CONTROL_ACTIVE 挡），"
                                "在航期间别切走这一页"})
    # 豆包 CLI 席进「本地电脑」的唯一门道（2026-11-28 作者口径 + 实测）：网页形态点不进本地电脑，
    # 必须先开会话的「云电脑」，再在对话里明写「切到本地电脑，然后<要做的事>」触发豆包自带的
    # 云→本地自动切换。命令里写清这句之后，CLI 不再报错、也确实落到本地电脑；**但工作档 agent
    # 一轮只回一句规划（「现在读取任务定义并进入 worktree」）就结束，不落盘**——
    # 所以它仍然不能当实现器，能当的是「宿主接管时的桌面手」。不拦，只把这两条说清。
    if "cli-anything-doubao" in str(task.get("implement_command") or "") \
            and task.get("implementer") != "host":
        warnings.append({"code": "doubao_no_local_computer",
                         "detail": "实现器是豆包 CLI 席：得在命令里写「切到本地电脑，然后…」才会落到本地电脑；"
                                   "而且工作档 agent 一轮只回一句规划就收尾，实测不落盘 ⇒ 这一轮不会有改动",
                         "fix": "要豆包真改文件只能走宿主接管（实现器改 host，人在桌面 App 会话里派活、"
                                "落 evidence/implement.done.json）；否则换有手的席（带工具的宿主）"})
    # shell 变量是硬坑（2026-11-28 定位）：implement_command 经 /bin/sh -c 展开，多字节字符紧邻
    # `$VAR` 时 sh 会把它切坏，CLI 拿到孤立代理码位，落盘时抛
    # `'utf-8' codec can't encode ... surrogates not allowed`（位置恒在 996 附近），整条实现器秒挂。
    # 判据：命令里出现 `$` 就报；给的字面路径是唯一稳妥写法。
    _raw = str(task.get("implement_command") or "")
    if "$" in _raw:
        warnings.append({"code": "implement_command_shell_var",
                         "detail": "implement_command 里有 `$`：它经 /bin/sh -c 展开，多字节字符贴着变量时"
                                   "会被切坏，CLI 直接抛 surrogates not allowed（本次实测三次复现）",
                         "fix": "把变量换成字面值（绝对路径、卡号都写死）；确实要传参就落到文件里让实现器去读"})
    if int(task.get("max_attempts", 1)) > 1 and not task.get("fix_command"):
        warnings.append({"code": "attempts_without_fix",
                         "detail": "max_attempts>1 但没有 fix_command ⇒ 实际只跑 1 次（不浪费钱，只是别指望自愈）"})
    # 成本上限缺失（D1，2026-11-24 加）：⛔ 别把「没写上限」当成「无限」。
    # 以前 `cost_ceiling=0` 等于成本闸开着——并行器一律传 0，闸就永远不响。
    # 现在没有上限＝不成立：要么写一个数，要么别跑。
    # 卡内命令先编译（1.30.40，2026-11-27 真事故）：一张卡自带的 test_command 括号从生下来
    # 就配不上（`[... for ... if ...)]`），跑到测试阶段必红，而失败正文里全是命令原文——
    # 红的是语法，读起来像实现坏了。⛔ 预检只看字段在不在（`validate_task`）从来不看编不编得起来。
    # 这里只编译 `python3 -c '<代码>'` 这一种能机械取的形态：取不出就不猜（⛔ 不执行命令）。
    for _field, _err in card_command_syntax_issues(task):
        blocking.append({
            "code": "card_command_syntax_error",
            "detail": f"{_field} 的 python 代码编不过：{_err}",
            "fix": f"改 {_field}：先本地单跑一遍（`python3 -c '<代码>'`）确认 rc=0 再发船；"
                   "多行代码改写成 heredoc 或独立脚本更稳",
        })
    # 改动落在 worktree 之外（1.30.40，2026-11-27 真事故）：卡的 allowed_paths 指向**另一个仓**时，
    # worktree 永远是空的 ⇒ 回执写「改动 0 个文件」、指纹是空集，diff 范围与保护路径这两类证据对它全瞎。
    # 不拦（这类卡确实存在，且 build/test/goal 读绝对路径照样真验），但必须在花钱前说清「哪几类证据不覆盖」。
    if repo is not None:
        _out = paths_outside_repo(repo, task.get("allowed_paths") or [])
        if _out:
            warnings.append({
                "code": "allowed_paths_outside_repo",
                "detail": f"allowed_paths 有 {len(_out)} 条落在 --repo 之外（{', '.join(_out[:3])}"
                          f"{'…' if len(_out) > 3 else ''}）⇒ 这些改动永远不进 worktree，"
                          f"「只改了允许路径」与「被测指纹」两类证据对它们无效",
                "fix": "把卡拆成两张（改哪个仓就在哪个仓开卡）；确实要跨仓，就在卡上写清本卡只由 "
                       "build/test/评审裁决，diff 与指纹不覆盖外部仓",
            })
    ceiling = task.get("cost_ceiling")
    if isinstance(ceiling, bool) or not isinstance(ceiling, (int, float)) or ceiling <= 0:
        blocking.append({"code": "cost_ceiling_unset",
                         "detail": f"cost_ceiling={ceiling!r} ⇒ 没有成本上限（等于成本闸一直开着）",
                         "fix": "给卡写一个大于 0 的 cost_ceiling：这张卡允许花的上限（单位随你的计价口径）"})
    # 验收落点越界（1.32.x，2026-11-30 拆卡实测）：acceptance 里点名要改的绝对路径，
    # 若不在本卡 allowed_paths 里，这卡管的是别人家的事——拆卡/并卡后最常见的残留形态。
    # ⛔ 只警告：路径还可能写在命令里、或落点靠目录推导，机器判不准；说清哪几条、去改哪。
    allowed = [str(p).rstrip("/") for p in (task.get("allowed_paths") or []) if isinstance(p, str)]
    stray = []
    for idx, item in enumerate(task.get("acceptance") or [], 1):
        if not isinstance(item, str):
            continue
        for path in _ABS_PATH_RE.findall(item):
            hit = [p for p in allowed if path == p or path.startswith(p + "/")]
            if not hit:
                # 只报「像落点」的路径：仓外系统目录（/usr、/tmp、/bin）不算验收落点。
                if path.startswith(("/usr/", "/bin/", "/tmp/", "/etc/", "/opt/", "/var/", "/dev/", "/proc/")):
                    continue
                stray.append((idx, path))
    if stray:
        shown = "、".join(f"第{idx}条:{path}" for idx, path in stray[:3])
        warnings.append({
            "code": "acceptance_outside_allowlist",
            "detail": f"acceptance 有 {len(stray)} 处落点不在 allowed_paths 里（{shown}"
                      f"{'…' if len(stray) > 3 else ''}）⇒ 改到那儿会判 outside_allowlist，或这卡管了别人家的事",
            "fix": "把落点补进 allowed_paths，或把这条验收拆到管那处目录的卡上（拆卡记 lineage.split_from）",
        })
    # 拆并血缘（1.32.x）：split_from 的来源卡必须还在、且仍 pending——
    # 已 committed 的卡拆不动（验收项搬过去没人执行），当场提醒别白写一遍。
    lineage = task.get("lineage") or {}
    if repo is not None and isinstance(lineage, dict):
        for key, want in (("split_from", "来源卡"), ("split_into", "承接卡")):
            for other in lineage.get(key) or []:
                try:
                    path = task_dir(Path(repo), other) / "task.json"
                    state = json.loads(path.read_text(encoding="utf-8")).get("state") if path.is_file() else None
                except (OSError, ValueError):
                    state = None
                if state is None:
                    warnings.append({
                        "code": "lineage_card_missing",
                        "detail": f"lineage.{key} 点了 {other}，但库里的 {want}读不到",
                        "fix": f"核对卡名拼写；还没建就先建卡再写 lineage，或把这一项删掉",
                    })
                elif state != "pending":
                    warnings.append({
                        "code": "lineage_card_not_pending",
                        "detail": f"lineage.{key} 点了 {other}，但它已是 {state} ⇒ 拆/并不过去（{want}不再执行）",
                        "fix": f"改成拆进一张 pending 卡；{other} 若确要重开，走 intake --force 得先把它收回 pending",
                    })
    return blocking, warnings


# 停因分级（2026-11-23 加，乙批）：停在 `stuck` 不等于「这活失败了」。
# 有些停因是在等外部条件（人答复、额度、合议定夺），有些是真做不下去（重试用尽、越界）。
# 分级的用处只有一个：回执要能一眼看出「在等谁做什么」，以及续跑算不算合理。
# ⛔ 分级不改裁决：ready 的合取条件一律不动，这里只多写两个字段。
STUCK_META = {
    "preflight_refused": ("fix_card", "改卡：按 refusals[].fix 补齐后再 run（这张卡还没花过钱）"),
    "adapter_missing": ("fix_card", "改卡：补 implement_command"),
    "acceptance_commands_missing": ("fix_card", "改卡：补 build_command 与 test_command"),
    "cost_ceiling": ("awaiting_budget", "等额度：提高 cost_ceiling 或另立预算后 run --resume"),
    "attempts_exhausted": ("rework", "人接手：看 evidence/attempts 与 result.md，改实现、补 fix_command，"
                                       "或写答复后 run --resume（尝试次数用尽后：改标准（验收/路径/命令/席次/max_attempts）会自动重开一段预算；"
                                       "--rework 丢弃 worktree 重来）"),
    "violations": ("rework", "人接手：改动越过 allowed_paths／protected_paths，先决定这些路径该不该动"),
    "tests_fail": ("rework", "人接手：build/test 没过，看 ledger 定位哪一步红"),
    # 2026-11-27 加（航次 61127LD）：实现器自己挂了，而下游碰巧过。以前落 unknown。
    "step_fail": ("rework", "实现器没跑起来（exit≠0）：先看实现席通道（GUI 后端／登录／探活），"
                             "⛔ 别去改代码——活可能上一轮就落好了，本轮只是实现器起不来"),
    # 2026-11-28 加：实现器挂了，但交接单已在 ⇒ 活已交付，只差走闸门。
    "step_fail_but_delivered": ("rework", "活已交付（evidence/implement.done.json 在）："
                                          "实现器这一轮没跑起来，但改动已落盘。"
                                          "直接 run --resume 走闸门，⛔ 别重跑实现器"),
    # 2026-11-28 加：首选与全部 fallback 通道都不可用。与 step_fail 分开——
    # 两者修法完全不同：no_channel 修通道/补 fallback，step_fail 查实现器为什么退出非零。
    "no_channel": ("awaiting_agent", "通道全断：首选与全部 fallback 都探活失败。"
                                     "① 修首选（豆包开 js_toggle／打开那个 App 刷新 token）；"
                                     "② 或给该席补 fallback 链；③ 或临时 crew assign 换一席。"
                                     "⛔ 别去改代码——代码没问题，是通道起不来"),
    # 2026-12-01 加（用户令「中途角色失效要自动降级」）：实现席既没报错也没落盘，
    # 是空转被看门狗收工（且降级链也没接住）。与 step_fail 分开：后者有退出码可查，
    # 这条连退出码都没有——查的是通道订阅／额度／网关排队。
    "sailor_stall": ("awaiting_agent", "实现席空转：既不输出也不落盘，被空转看门狗收工"
                                      "（降级链也没接住）。"
                                      "① 换一条能出声的通道（crew assign sailor）；"
                                      "② 或调 AURORA_PROGRESS_KILL 放宽阈值；"
                                      "③ 查该通道是不是在网关排队／额度耗尽。"
                                      "⛔ 别去改代码——它连一行都没写"),
    # 2026-11-27 加：闸红但属登记/编码类琐碎事项。活没干错，是手续没走完。
    # 与 tests_fail 分开记，是为了让「搁浅」这个词不再误导人以为活没干完。
    "tests_fail_trivial": ("rework", "琐碎失败：活没干错，是登记手续没走完"
                                       "（新件没进 CI/README/授权，或 subprocess 缺 encoding）。"
                                       "看回执 trivial_failure 字段拿逐条修法；补完 run --resume"),
    "acceptance_vote": ("awaiting_panel", "等合议：看 evidence/escalation.json 定夺"),
    "host_implement_required": ("awaiting_agent", "等宿主实现：改完代码写 evidence/implement.done.json，再 run --resume"),
    "host_handoff_invalid": ("awaiting_agent", "宿主交接单不是合法 JSON：改 evidence/implement.done.json 后 --resume"),
    "reviews_vote": ("awaiting_panel", "等合议：看 evidence/escalation.json 定夺"),
    "waiting_host_signature": ("awaiting_host", "等宿主逐条核验收款并签字；签字只对本轮 run_id／episode 有效"),
    "reviewer_unavailable": ("awaiting_agent", "等评审通道恢复或换席；这是通道未形成判断，⛔ 不触发实现器修复"),
    "review_invalid": ("awaiting_panel", "评审票无效：看 evidence/receipt.json 的票面与身份，补齐有效票后再 --resume"),
    "review_substantive_fail": ("fix", "评审给出有效实质失败：按票面 reason 修复后 --resume"),
    "goal": ("rework", "人接手：goal_check 未过或缺证据，缺证据不补判"),
    "unknown": ("unknown", "未分类停因：先看 evidence/ 与 result.md 再定"),
}


def stuck_meta(reason):
    """把停因映射成 (resume_kind, waiting_on)；未知停因不猜，落 unknown。"""
    kind, hint = STUCK_META.get(reason or "unknown", STUCK_META["unknown"])
    return {"resume_kind": kind, "waiting_on": hint}


def enrich_stuck(payload, reason=None, state=None):
    """给任何要落盘的 stuck 材料补 resume_kind／waiting_on（已有值不覆盖）。

    `state` 参数给 save_task 用：那张卡的 evidence 只是一段摘要，自己不带 state，
    要靠调用方把这张卡的状态递进来，否则永远判不成 stuck。
    """
    if not isinstance(payload, dict):
        return payload
    if (payload.get("state") or state) != "stuck":
        return payload
    reason = reason or payload.get("reason") or "unknown"
    for key, value in stuck_meta(reason).items():
        payload.setdefault(key, value)
    return payload


def lane_unavailable_receipt(task_id, prior_receipt, detail, reasons):
    receipt = dict(prior_receipt or {})
    previous_reason = receipt.get("reason")
    previous_stage = receipt.pop("blocking_stage", None)
    if previous_reason and previous_reason != "lane_unavailable":
        receipt["previous_reason"] = previous_reason
    if previous_stage:
        receipt["previous_blocking_stage"] = previous_stage
    receipt.update({
        "task_id": task_id,
        "state": "stuck",
        "reason": "lane_unavailable",
        "blocked_reason": "lane_unavailable",
        "waiting_on": "等航道释放后 run --resume",
        "resume_kind": "awaiting_agent",
        "lane_reason": detail,
        "lane_reasons": list(reasons),
        "updated_at": utc_now(),
    })
    return receipt


def write_receipt(path, receipt, reason=None):
    """统一出口：回执落盘前一律过一遍 enrich_stuck（⛔ 别绕过它直接 write_json）。"""
    if isinstance(receipt, dict):
        # 投递结果不明的（E 批）：回执里点名，⛔ 不改裁决、⛔ 不把 maybe 当失败。
        pending = pending_deliveries(path.parent.parent)
        if pending:
            receipt["delivery_pending"] = [{"key": item.get("key"), "at": item.get("at")} for item in pending]
        else:
            receipt.pop("delivery_pending", None)
    write_json(path, enrich_stuck(receipt, reason))
    if isinstance(receipt, dict) and (receipt.get("state") == "stuck"):
        try:
            executor_layer.write_resume_brief(Path(path).parent.parent, receipt)
        except Exception as exc:
            log(Path(path).parent.parent, "resume-brief failed: %s" % exc)

# ── E 批（2026-11-25）：来源游标、投递三态、用户规则读不到就停 ────────────
# 这一批借自一份外部判读（B 站 BV1PX1wzyE7P，Anthropic「Building effective
# agent automations」）：定时/长程任务最容易错的地方不是「模型不会做」，而是三件记账事故——
# ① 用固定时间窗代替「上次读到哪」⇒ 晚跑漏、早跑重；
# ② 外部动作还没确认就把进度记成完成 ⇒ 下一轮以为发过了，内容真丢；
# ③ 用户规则（偏好）读不到就退回默认值 ⇒ 卡的约束悄悄失效。
# 本批只做机械部分：⛔ 不替实现器决定读什么、⛔ 不替投递方判定成没成。
SOURCE_FIELDS = ("cursor", "last_ok_at", "last_fail")
DELIVERY_STATUSES = ("confirmed", "maybe", "not_sent")


def validate_sources(task):
    """`sources` 的形状校验（可选字段）。只验形状；游标语义由卡上的命令自己解释。"""
    if "sources" not in task:
        return
    sources = task["sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources must be a non-empty list of {name, cursor?} objects")
    names = []
    for item in sources:
        if not isinstance(item, dict):
            raise ValueError("sources entries must be objects")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("sources entries need a non-empty name")
        names.append(name.strip())
        for key in SOURCE_FIELDS:
            if key in item and item[key] is not None and not isinstance(item[key], str):
                raise ValueError(f"sources[{name}].{key} must be a string or null")
    if len(set(names)) != len(names):
        raise ValueError("sources names must be unique")


def sources_path(directory):
    return directory / "sources.json"


def read_sources(directory):
    """读这张卡的游标账；没有／坏了按空账处理（游标仍有卡集声明的初值兜底）。"""
    path = sources_path(directory)
    if not path.exists():
        return {}
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "sources.json 无法解析，按空账处理")
        return {}
    sources = data.get("sources") if isinstance(data, dict) else None
    return sources if isinstance(sources, dict) else {}


def resolve_sources(task, directory):
    """卡集声明 ∪ 已记录的游标。名字以卡集为准，⛔ 不许记出一个卡上没声明的来源。"""
    resolved = {}
    for item in (task.get("sources") or []):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        resolved[name] = {key: item.get(key) for key in SOURCE_FIELDS}
    for name, entry in read_sources(directory).items():
        if name in resolved and isinstance(entry, dict):
            for key in SOURCE_FIELDS:
                if key in entry:
                    resolved[name][key] = entry[key]
    return resolved


def write_sources(directory, task_id, sources):
    write_json(sources_path(directory),
               {"task_id": task_id, "updated_at": utc_now(), "sources": sources})


def update_source(task, directory, name, cursor=None, fail=None):
    """推进或标记一个来源。读失败**只记 last_fail，游标不动**——这条是整批的核心。

    「没读到」和「今天没有新内容」是两件事。把前者记成后者，下一轮就再也不会回头补。
    """
    resolved = resolve_sources(task, directory)
    if name not in resolved:
        raise AuroraError(
            f"source not declared on this card: {name!r}",
            fix=("卡集里先给这个来源一个名字：`\"sources\": [{\"name\": \"" + name +
                 "\", \"cursor\": null}]`，重跑 `init` 后再记（⛔ 别只改 .aurora 里的 task.json）"),
            code=2,
        )
    entry = resolved[name]
    if fail is not None:
        entry["last_fail"] = str(fail) if fail else utc_now()
    if cursor is not None:
        entry["cursor"] = str(cursor)
        entry["last_ok_at"] = utc_now()
        entry["last_fail"] = None
    write_sources(directory, task.get("id") or "", resolved)
    return entry


def delivery_path(directory):
    return directory / "evidence" / "delivery.json"


def read_delivery(directory):
    path = delivery_path(directory)
    if not path.exists():
        return []
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "delivery.json 无法解析，按空账处理")
        return []
    records = data.get("records") if isinstance(data, dict) else None
    return records if isinstance(records, list) else []


def effective_deliveries(records):
    """每个 key 保留最新结果；已有 confirmed 时，迟到的回执只留在原账。"""
    latest = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        key = str(record.get("key") or "")
        if key.strip() and latest.get(key, {}).get("status") != "confirmed":
            latest[key] = record
    return list(latest.values())


def pending_deliveries(directory):
    return [record for record in effective_deliveries(read_delivery(directory))
            if record.get("status") == "maybe"]


def record_delivery(directory, task_id, status, key, note=None):
    """记一条投递结果。`confirmed` 幂等：同一个 key 已经 confirmed 过就不再记第二遍。"""
    if status not in DELIVERY_STATUSES:
        raise AuroraError(f"invalid delivery status: {status!r}",
                          fix="只认 confirmed／maybe／not_sent 三档", code=2)
    key = str(key or "")
    if not key.strip():
        raise AuroraError("delivery key required", fix="给一个幂等键（标题／消息号／文件名都行）", code=2)
    records = read_delivery(directory)
    confirmation = next((entry for entry in records if isinstance(entry, dict)
                         and str(entry.get("key") or "") == key and entry.get("status") == "confirmed"), None)
    if status == "confirmed" and confirmation is not None:
        return {"status": "duplicate", "key": key, "at": confirmation.get("at"),
                "detail": "这个 key 已经 confirmed 过：⛔ 不重复记账"}
    record = {"status": status, "key": key, "at": utc_now(), "task_id": task_id}
    if note:
        record["note"] = str(note)
    records.append(record)
    write_json(delivery_path(directory),
               {"task_id": task_id, "updated_at": utc_now(), "records": records})
    if confirmation is not None:
        return {**record, "effective_status": "confirmed"}
    return record


def verify_rules_readable(repo, task, directory):
    """用户规则（卡内副本）读不到就停，⛔ 不退回默认值。

    卡集（`.aurora/tasks.json`）是裁决正本；卡内 `task.json` 只是给人看的副本。
    副本坏了说明「这张卡的规则来源不明」，不是「没有规则」。这里只做两件事：
    ① 副本存在但解析不了 ⇒ 抛错停跑；② 副本与卡集在 allowed_paths／protected_paths 上不一致 ⇒ 警告。
    """
    copy_path = directory / "task.json"
    if not copy_path.exists():
        return []
    try:
        copy = read_json(copy_path)
    except (json.JSONDecodeError, ValueError, OSError) as exc:
        raise AuroraError(
            f"hard_gate_unreadable: 卡内副本 {copy_path} 读不出来（{exc}）",
            fix=("这张卡的规则来源不明，⛔ 不按默认值继续跑。修法二选一："
                 "① 从卡集重铺 `init --file <卡集.json>`（⛔ 会丢 worktree 字段，先 status --json 留档）；"
                 "② 从 `status --json` 的旧记录重建副本。"),
            code=EXIT_PREFLIGHT,
        )
    warnings = []
    if isinstance(copy, dict):
        for key in ("allowed_paths", "protected_paths"):
            if key in copy and copy.get(key) != task.get(key):
                warnings.append({"code": "card_copy_stale",
                                 "detail": f"卡内副本的 {key} 与卡集不一致，裁决按卡集"})
    return warnings


REPLY_FIELDS = ("from", "text", "at")


def write_reply(repo, task_id, text, sender="human"):
    """人给这张卡留一句答复（2026-11-23 加，乙批）。

    park 之后要能续跑，光「人接手」不够——答复得有个一等位置放下来，
    否则 `run --resume` 只能拿同一份旧卡再跑一遍。答复落
    `.aurora/tasks/<id>/reply.json`，⛔ 不写 tasks.json（卡集仍是裁决正本）。
    """
    if not isinstance(text, str) or not text.strip():
        raise AuroraError("reply text required", fix='给 `reply --text "你的答复"` 一个非空字符串')
    directory = task_dir(repo, task_id)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"from": str(sender), "text": text.strip(), "at": utc_now()}
    write_json(directory / "reply.json", payload)
    return directory / "reply.json", payload


def read_reply(directory):
    """读答复；没有就返回 None。坏文件按缺失处理，⛔ 不因此中止航次。"""
    path = directory / "reply.json"
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "reply.json 无法解析，按缺失处理")
        return None
    if not isinstance(data, dict) or not str(data.get("text") or "").strip():
        return None
    return data


def ledger_append(directory, entry):
    """丙批（2026-11-23 加）：统一执行账本。每次外部命令一条，只记事实，⛔ 不参与裁决。

    `source` 目前恒为 `live`（本轮真跑）；缓存（T1）落地时必须写 `cached` 并附指纹，
    `counts_toward_ready` 标明这一条能不能进 ready 合取（implement/fix/panel/feedback 不能）。
    """
    path = directory / "evidence" / "ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ── 持久预算账本（D1/D2，2026-11-24 加）────────────────────────────────────
# 每卡一份：`.aurora/tasks/<id>/ledger.json`。
# ⛔ 与 `evidence/ledger.jsonl` 不是一回事：那份是「每条外部命令一行」的执行流水（只记事实）；
#    这份是**预算账**——这张卡已经用掉几次尝试、累计花了多少。续跑能不能再花一次钱，看它。
LEDGER_FILE = "ledger.json"

# 外部命令自报花费的格式：单独一行 `cost: 0.6` 或 `AURORA_COST=0.6`。
# ⛔ 不猜别的形状：没有按调用回报用量的适配器就报不出花费——那时成本闸只能按**已知**的那部分挡，
#    ⛔ 也不把「没报」当成「没花」（那是未知，不是零）。
COST_LINE_RE = re.compile(r"^\s*(?:AURORA_)?cost\s*[:=]\s*(\d+(?:\.\d+)?)\s*$",
                           re.IGNORECASE | re.MULTILINE)


def ledger_path(directory):
    """这张卡的预算账本在哪。"""
    return Path(directory) / LEDGER_FILE


def read_ledger(directory):
    """读预算账本。⛔ 读不到就当空账本继续（不猜内容），⛔ 不因为账本坏了就不跑这张卡。"""
    empty = {
        "task_id": None,
        "episode": 0,
        "episodes": [],
        "attempts": [],
        "cost": 0.0,
        "cost_declared": 0.0,
        "skipped_reason": None,
    }
    path = ledger_path(directory)
    if not path.exists():
        return empty
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "ledger.json 读不出来，按空账本继续（⛔ 不猜里面的内容）")
        return empty
    if not isinstance(data, dict):
        return empty
    merged = dict(empty)
    merged.update(data)
    if not isinstance(merged.get("attempts"), list):
        merged["attempts"] = []
    if not isinstance(merged.get("episodes"), list):
        merged["episodes"] = []
    for key in ("cost", "cost_declared"):
        try:
            merged[key] = float(merged.get(key) or 0.0)
        except (TypeError, ValueError):
            merged[key] = 0.0
    try:
        merged["episode"] = int(merged.get("episode") or 0)
    except (TypeError, ValueError):
        merged["episode"] = 0
    return merged


def write_ledger(directory, data):
    """原子写预算账本：先写同目录临时文件，再 `os.replace` 换名。

    ⛔ 为什么必须原子：账本是「续跑还能不能再花一次钱」的凭据。写到一半被 kill，
    下一次续跑读到半截 JSON，预算就算错了——那正是这条要防的事。
    `os.replace` 是 rename(2)：换名要么整体生效、要么完全没生效，不会留下半截文件。
    """
    path = ledger_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload["updated_at"] = utc_now()
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".ledger-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def episode_attempts(ledger, episode):
    """当前这段（episode）里已经用掉的尝试次数。"""
    return [item for item in ledger.get("attempts", [])
            if isinstance(item, dict) and item.get("episode") == episode]


def start_episode(ledger, reason, standard_fp=None):
    """开新的一段预算：上一段的尝试作废（人明确换了标准／明确重来／换卡集重开）。

    ⛔ 历史一条都不删：`attempts` 只追加，`episodes` 记下每次换段的来由。
    ⛔ 累计花费**不**清零——`cost_ceiling` 是这张卡的上限，不是这一段的。
    """
    episodes = list(ledger.get("episodes") or [])
    episode = int(ledger.get("episode") or 0) + 1
    episodes.append({"episode": episode, "reason": reason, "started_at": utc_now(),
                     "standard_fp": standard_fp})
    ledger["episode"] = episode
    ledger["episodes"] = episodes
    return ledger


def reported_cost(output):
    """从一条外部命令的输出里读它自报的花费；没报就是 None（⛔ 不当 0 装）。"""
    if not output:
        return None
    found = COST_LINE_RE.findall(output)
    if not found:
        return None
    try:
        return float(found[-1])
    except ValueError:
        return None


def review_outputs(reviews):
    """把评审结果摊平成「一条命令一份输出」，⛔ 两种形状都认（legacy 列表／majority 投票表）。"""
    outputs = []
    if isinstance(reviews, dict):
        for vote in reviews.get("votes") or []:
            if isinstance(vote, dict) and vote.get("reused_from"):
                continue
            result = vote.get("result") if isinstance(vote, dict) else None
            outputs.append((result or {}).get("output"))
    elif isinstance(reviews, list):
        for item in reviews:
            result = item.get("result") if isinstance(item, dict) else None
            outputs.append((result or {}).get("output"))
    return outputs


def measure_round_cost(*results):
    """这一轮实测花了多少：把各阶段命令**自报**的花费加起来。

    返回 (总额, 自报了几条)。没自报花费的阶段不计入——⛔ 那叫「没报」，不叫「没花」。
    """
    total = 0.0
    reported = 0
    for result in results:
        if not isinstance(result, dict):
            continue
        value = reported_cost(result.get("output"))
        if value is None:
            continue
        total += value
        reported += 1
    return round(total, 6), reported


def _decode_timeout_output(exc):
    """`text=True` 下 `TimeoutExpired.stdout` 仍是 bytes（CPython 行为）——
    直接塞进 receipt 会让 `json.dumps` 抛 TypeError，整条航次收不了尾（2026-11-23 补）。"""
    captured = exc.stdout or ""
    if isinstance(captured, bytes):
        captured = captured.decode("utf-8", "replace")
    return captured[-8000:]


def ignored_paths(repo):
    """被 `.gitignore` 忽略的未跟踪文件（2026-11-23 补）。

    `changed_paths` 走 `ls-files --others --exclude-standard`，看不见这些文件；
    于是命令在被忽略的路径外写文件，路径闸也不会报。这里只取名字供提交闸复核。

    2026-11-28 修（l4st-account 卡实测）：执行器自己的运行时目录（`<工具目录>/` 下的
    `*.md` / `mcp.json` / `rules`）一开就自动生成，且仓主早已把它写进 `.gitignore`。
    旧版把它当「命令在被忽略路径外写文件」⇒ commit 直接
    `ignored_path_outside_allowlist: <工具目录>/` 卡死。
    判据：**工具自建的运行时目录不是实现器的改动**，⛔ 不该进提交闸的白名单复核。
    """
    TOOL_DIRS = channels.tool_dirs()
    # 2026-11-28 补：macOS / 编辑器 / 测试缓存的元数据，同样不是实现器的改动。
    # 现场：zojuta-lite 卡因 `.DS_Store` 卡在 commit 闸（仓主早写进 .gitignore 了）。
    result = run_git(repo, "status", "--porcelain", "--ignored")
    names = []
    for line in result.stdout.splitlines():
        if line.startswith("!! "):
            name = line[3:].strip()
            if any(name == d.rstrip("/") or name.startswith(d) for d in TOOL_DIRS):
                continue
            # ⛔ 缓存／依赖／构建产物用模块级 `_is_tool_cache`，不在这里再写一套。
            if _is_tool_cache(name):
                continue
            # 61128QA：worktree 根部的 loop.jsonl 是引擎自己的结构化日志，
            # 与 scan_violations 同一判据；⛔ 把运行证据当无证渔货，也⛔ 顺手提交。
            if _is_engine_artifact(name):
                continue
            names.append(name)
    return sorted(names)


# ── 缓存／构建产物：唯一权威定义（2026-11-28 合并三处重复）────────────────
# 为什么要合并：同一件事（「这条路径算不算跑命令的副产物」）曾经在三个地方各写一套：
#   ① ignored_paths 的缓存目录表（4 项）
#   ② worktree_fingerprint 的产物目录表（15 项）
#   ③ scan_violations 的缓存目录表（9 项）
# 三套集合不同 ⇒ 同一份改动在三处得出不同结论：commit 说「不算改动」、越界扫描说「越界」、
# 指纹说「树变了」。实测：`scripts/__pycache__/old.pyc` 被 outside_allowlist 拦下，
# 而它只是跑过一次 Python 的副产物。
# 判据：**凡是「这个算不算 X」的判断，只允许一个函数**。⛔ 别为了「局部顺手」再写第二套。
_is_tool_cache = runtime_policy.is_tool_runtime
_is_engine_artifact = runtime_policy.is_engine_artifact
_ENGINE_ARTIFACTS = runtime_policy.ENGINE_ARTIFACTS


def worktree_fingerprint(path):
    """被测内容指纹（丙批）：worktree 相对 HEAD 的改动＋未跟踪文件内容。

    commit hash 不够——实现器的改动是未提交内容，同一 HEAD 下不同实现会撞键。

    **2026-11-25 修两处**：
    ① 去掉 512 KB 上限。旧版对大于 512 KB 的未跟踪文件**只哈希文件名、不哈希内容**——
       两个不同的 600 KB 产物指纹相同，`--resume` 会误判「worktree 没变」而跳过实现器，
       等于把新产物当成旧的复用。这正是「指纹只覆盖 ≤512 KB」那条自认缺口。
    ② 改流式读。整份 `read_bytes()` 会把大文件一次读进内存；分块喂 hasher 只占 64 KB。
       ⛔ 不是性能优化，是让「去掉上限」这件事真的能跑在大文件上而不炸内存。
    """
    path = Path(path)
    diff = run_git(path, "diff", "HEAD")
    status = run_git(path, "status", "--porcelain=v1", "-uall", "-z")
    untracked = run_git(path, "ls-files", "--others", "--exclude-standard", "-z")
    digest = hashlib.sha256()
    digest.update((diff.stdout or "").encode("utf-8", "ignore"))
    status_paths = runtime_policy.normalize_fingerprint_entries(
        runtime_policy.parse_porcelain_z(status.stdout), repo_base=str(path))
    digest.update("\0".join(status_paths).encode("utf-8", "surrogateescape"))
    untracked_paths = runtime_policy.normalize_fingerprint_entries(
        (name for name in (untracked.stdout or "").split("\0") if name), repo_base=str(path))
    for name in untracked_paths:
        digest.update(name.encode("utf-8", "ignore"))
        candidate = path / name
        try:
            if not candidate.is_file():
                continue
            # 流式：分块喂 hasher，⛔ 不整份读进内存。
            with open(candidate, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
        except OSError:
            # 读不到就只留名字（已在上面 update 过），⛔ 不假装读到了内容。
            digest.update(b"<unreadable>")
    return "sha256:" + digest.hexdigest()[:32]


def validate_host_handoff(marker, worktree_path=None, prior_receipt=None):
    """返回 (交接单, 错误, 指纹是否已核)。旧交接可无指纹，但不得冒充已核。"""
    marker = Path(marker)
    try:
        handoff = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"交接单不可读或不是合法 JSON：{exc}", False
    if not isinstance(handoff, dict):
        return None, "交接单顶层必须是 JSON 对象", False
    files = handoff.get("files_changed")
    file_list = lambda value: (isinstance(value, list)
                               and all(isinstance(item, str) and item.strip() for item in value))
    if not (file_list(files)
            or (isinstance(files, dict)
                and all(isinstance(name, str) and name.strip() and file_list(items)
                        for name, items in files.items()))):
        return None, ("files_changed 必须是文件名字符串数组，或仓名→文件名字符串数组的对象"
                      "（允许空数组／空对象）"), False
    if not isinstance(handoff.get("gates"), dict):
        return None, "gates 必须是 JSON 对象", False
    if not isinstance(handoff.get("why_host"), str) or not handoff["why_host"].strip():
        return None, "why_host 必须是非空字符串", False
    declared = handoff.get("worktree_fingerprint") or handoff.get("fingerprint")
    if declared is not None and not isinstance(declared, str):
        return None, "worktree_fingerprint 必须是字符串", False
    if not worktree_path or not Path(worktree_path).exists():
        return handoff, ("声明了指纹但 worktree 不存在" if declared else None), False
    expected = declared or (prior_receipt or {}).get("fingerprint")
    if not expected:
        return handoff, None, False
    current = worktree_fingerprint(worktree_path)
    if current != expected:
        return None, f"worktree 指纹不一致：交接声明 {expected}，当前 {current}", False
    return handoff, None, True


# stage → events.jsonl kind 的唯一映射（2026-11-28 用户令「全批」统一词表）。
# ⛔ 此前三套词互不一致，且有两个静默丢事件的洞：
#   ① `EVENT_KIND_BY_STAGE` 的键写的是 `impl`，主循环却传 `implement`/`fix` ⇒ 实现/修复
#      两阶段的事件从没落进 events.jsonl（映射 miss，返回 None 静默跳过）。
#   ② `panel`/`feedback` 都塌成 `review`，账本上看不出「分歧闸面板」「反馈命令」与
#      「评审票」的区别——这是视频《流式输出》教的「event 要有 type、按 type 分发」的反面。
# 现在定死一份：AURORA_STAGE / ledger.stage 走「阶段名」（implement/fix/build/…，外部契约，
# 命令侧拿它做网关路由，⛔ 不改名以免破坏 `[ "$AURORA_STAGE" = review ]` 这类判断）；
# events.jsonl 的 kind 是「账本事件类型」（机器侧），由这里一对一桥接，⛔ 谁也别再自己造词。
EVENT_KIND_BY_STAGE = {
    "implement": "impl",            # 首轮实现（kind 沿用历史值 impl）
    "fix": "fix",                   # 修复轮：独立 kind，⛔ 不再混进 impl
    "build": "build",
    "test": "test",
    "goal": "goal",
    "review": "review",             # 代码审查票
    "acceptance_review": "review",  # 验收票：与代码审查票同 kind（都是评审，靠 reviewer_id 区分）
    "feedback": "feedback",         # 反馈命令：独立 kind（说明性、不进裁决，⛔ 不再塌成 review）
    "panel": "panel",               # 分歧闸面板：独立 kind（当前不走 run_stage_command，映射留作全表）
}


def _attempt_no(directory):
    """第几轮：从 task.json 的 evidence.attempts 数出来；读不到就留 null，⛔ 猜 1。"""
    try:
        record = read_json(Path(directory) / "task.json")
        return len((record.get("evidence") or {}).get("attempts") or []) + 1
    except (OSError, ValueError, TypeError):
        return None


def record_stage_event(directory, stage, command, result, task=None, decision_id=None):
    """把一次阶段执行写成一条本地事件（旁路，⛔ 不参与裁决）。

    为什么要有：控制面（DeskFleet/ssh）消失后，执行机本地仍要能回答「跑到哪一步、
    最后一条事件是几号」——这是禅院塔 §2.170 判据⑥的落地件。
    """
    kind = EVENT_KIND_BY_STAGE.get(stage)
    if kind is None:
        return None
    identity = (task or {}).get("current_run") or {}
    return executor_layer.append_event(
        directory, kind, attempt=_attempt_no(directory), name=command,
        exit_code=result.get("exit"), tail=result.get("output") or "",
        task_id=(task or {}).get("id"),
        episode_id=identity.get("episode_id", identity.get("episode")),
        launch_id=identity.get("launch_id"),
        run_id=identity.get("run_id"),
        attempt_id=identity.get("attempt_id"),
        policy_version=identity.get("policy_version"),
        evidence_bundle_hash=result.get("tested_fingerprint_after"),
        decision_id=decision_id,
    )


# ── 席位与网关账（1.30.39，禅院塔 §2.365「派单先要一句复述」/§2.391「额度不是否决」）──
# 两件小事，都是为了让「这一轮是谁在跑、花了多少」不再只活在人的记忆里：
#   ① seat_of()：从命令里读出席位标记，落进账本与回执——换席是事实，不是传言。
#   ② gateway_cost()：卡声明 cost_mode=gateway 时，钱以网关的计数为准（引擎那本软账照记）。
# ⛔ 都不当身份证明：seat 只是标记，网关读数读不到就明说降级，⛔ 不填 0 装成没花钱。
_SEAT_PATTERNS = (r"AUR_SEAT=([^\s\"']+)", r"AUR_TIER=([^\s\"']+)", r"--model[=\s]+([^\s\"']+)")


def seat_of(command):
    """从命令里读席位线索：`SEAT/TIER` 这种朴素串，读不到返回 None。"""
    text = str(command or "")
    got = []
    for pattern in _SEAT_PATTERNS:
        hit = re.search(pattern, text)
        if hit and hit.group(1) not in got:
            got.append(hit.group(1))
    return "/".join(got) if got else None


def gateway_cost(key):
    """读网关（magpie）那把钥匙已花的钱：`(cost, why)`。读不到 cost 为 None，why 说清原因。"""
    if not key:
        return None, "成本口径是 gateway，但卡上没写 gateway_key"
    # ⛔ 不写死某个人的家目录：先看 PATH，再落到 `~/.local/bin`（公开仓里换机器也对）。
    exe = shutil.which("magpie") or str(Path.home() / ".local" / "bin" / "magpie")
    if not os.path.exists(exe):
        return None, "本机没有 magpie ⇒ 网关账读不到"
    try:
        done = subprocess.run([exe, "gateway-key", "limit", str(key), "list"],
                              capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"magpie gateway-key 跑不起来：{exc}"
    text = (done.stdout or "") + (done.stderr or "")
    hit = re.search(r"(?:cost|USD|\\$)\D{0,4}([0-9]+(?:\.[0-9]+)?)", text, re.I)
    if not hit:
        return None, "网关输出里没有 cost 数字（钥匙没设预算，或 magpie 没在跑）"
    return float(hit.group(1)), "来自 magpie gateway-key"


def run_stage_command(directory, task, stage, command, cwd, counts_toward_ready,
                      deadline=None, extra_env=None, reviewer_id=None):
    """跑一条外部命令并记一条账本（丙批）。"""
    result = None
    # 评审阶段单独预算（2026-11-25 加）：评审要读文件、跑闸门、逐条判，
    # 比实现器慢得多。实测 geo-parity-p0：实现 102 s 过，评审 300 s 被杀。
    # ⛔ 缺省取 timeout_seconds 的 3 倍——「评审慢」不是「评审不合格」。
    base_timeout = float(task["timeout_seconds"])
    if stage in ("review", "acceptance_review", "panel"):
        base_timeout = float(task.get("review_timeout_seconds") or base_timeout * 3)
    timeout = base_timeout
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result = {
                "ok": False, "exit": None, "timeout": True,
                "total_timeout": True,
                "output": "total_timeout_exceeded：航次总预算已耗尽，本阶段未启动（不是阶段 timeout=0）",
                "elapsed_seconds": 0.0,
            }
        else:
            timeout = min(timeout, remaining)
            if timeout < base_timeout:
                log(directory, "%s 阶段预算 %.0fs ⇒ 受航次总预算约束，实际 %.0fs"
                    % (stage, base_timeout, timeout))
    if result is None and task.get("approval_required"):
        gate = executor_layer.consume_approval(directory, command,
                                               paths=task.get("approval_paths"), attempt=_attempt_no(directory))
        if not gate["ok"]:
            result = {"ok": False, "exit": 126, "timeout": False,
                      "output": "approval_required: %s（aurora approve --task %s）"
                                % (gate["reason"], task.get("id")), "elapsed_seconds": 0.0}
    if result is None:
        env = stage_env(task, stage, directory)
        if extra_env:
            env.update(extra_env)
        # 验靶命令里写死的主仓绝对路径改指向 worktree；实现器仍读主仓任务真源，不重写。
        if (stage in ("build", "test", "goal", "review", "acceptance_review", "panel", "feedback")
                and env.get("AURORA_WORKTREE")):
            _REBASE_SKIPS.clear()
            _REBASE_MISSING_TARGETS.clear()
            _rebased = _rebase_to_worktree(command, env.get("AURORA_REPO"), env["AURORA_WORKTREE"])
            if _rebased != command:
                log(directory, "%s 命令里的主仓路径已改指向 worktree（测的与改的是同一棵树）" % stage,
                    event="rebase_to_worktree")
                command = _rebased
            if _REBASE_MISSING_TARGETS:
                log(directory, ("%s 有 %d 条路径改向 worktree、但该文件此刻还不存在（父目录在＝这块子树已检出，"
                                "缺＝本卡尚未交付，红得诚实）：%s")
                    % (stage, len(_REBASE_MISSING_TARGETS), "、".join(_REBASE_MISSING_TARGETS[:3])),
                    event="rebase_target_not_yet_produced")
                _REBASE_MISSING_TARGETS.clear()
            if _REBASE_SKIPS:
                log(directory, ("%s 有 %d 条主仓路径不在本卡 worktree（稀疏检出），**保持主仓**：%s"
                                "——不回退会 exit 2 变 unknown，见 2026-12-01 订正")
                    % (stage, len(_REBASE_SKIPS), "、".join(_REBASE_SKIPS[:3])),
                    event="rebase_skipped_missing_in_worktree")
                _REBASE_SKIPS.clear()
        # build/test 的证据必须钉在被验版本上（61128SA）：长测试跑着时 worktree
        # 被 rebase／修补，旧进程的 rc=0 不能冒充新树结论。启动与完成各量一次；
        # 不一致只标 drift，由 run_task 统一判红，⛔ 不在这里篡改进程退出码。
        _fp_before = worktree_fingerprint(cwd) if stage in ("build", "test") else None
        # 回显前缀带上阶段名（2026-11-25）：长阶段里一眼看出这行是评审席说的
        # 还是实现器说的。⛔ 不带阶段名的话，300 秒滚动里全是「│ xxx」，分不清谁在说。
        result = run_command(command, cwd, timeout, env=env, label=stage, directory=directory)
        if _fp_before is not None:
            _fp_after = worktree_fingerprint(cwd)
            result["tested_fingerprint_before"] = _fp_before
            result["tested_fingerprint_after"] = _fp_after
            result["tested_fingerprint_drift"] = _fp_before != _fp_after
            if result["tested_fingerprint_drift"]:
                log(directory, "%s fingerprint drift：启动与完成的被验树不同，本轮结论作废" % stage,
                    event="test_fp_drift", before=_fp_before, after=_fp_after)
        # 正文抽取已在 `run_command` 的 `finish_output()` 里做过（第七层）：
        # ⛔ 抽取必须在截断之前，否则拿到的是残片。这里只兜底「跑完才发现是信封」
        # 的情形（比如 `result` 是外部注入的），⛔ 不重复抽第二次。
        if not result.get("output_source"):
            raw = result.get("output") or ""
            body, how = extract_assistant_text(raw)
            if how:
                result["raw_output"] = raw
                result["output"] = body
                result["output_source"] = how
        how = result.get("output_source")
        if how and how != "assistant_text":
            log(directory, "output 抽取：%s（正文缺失，原始 JSON 已另存）" % how)
    stage_decision_id = runtime_policy.new_decision_id()
    identity = task.get("current_run") or {}
    entry = {
        "at": utc_now(),
        "stage": stage,
        "command": command,
        "seat": seat_of(command),
        "decision_id": stage_decision_id,
        "task_id": task["id"],
        "episode_id": identity.get("episode_id", identity.get("episode")),
        "episode": identity.get("episode", identity.get("episode_id")),
        "launch_id": identity.get("launch_id"),
        "run_id": identity.get("run_id"),
        "attempt_id": identity.get("attempt_id"),
        "policy_version": identity.get("policy_version"),
        # 通道事实与裁决分开：快照型执行器退出码 2 可能是工具失败，但进程确实在流式回话。
        # 有 stdout 行数 ⇒ 不是「零输出死通道」，供上层分诊，⛔ 不改 ok 本身。
        "output_lines": int(result.get("output_lines") or 0),
        "exit": result.get("exit"),
        "ok": bool(result.get("ok")),
        "timeout": bool(result.get("timeout", False)),
        "elapsed_seconds": result.get("elapsed_seconds"),
        "source": "live",
        "counts_toward_ready": bool(counts_toward_ready),
    }
    for _fp_key in ("tested_fingerprint_before", "tested_fingerprint_after",
                    "tested_fingerprint_drift"):
        if _fp_key in result:
            entry[_fp_key] = result[_fp_key]
    if result.get("tested_fingerprint_after"):
        entry["evidence_bundle_hash"] = result["tested_fingerprint_after"]
    if reviewer_id is not None:
        entry["reviewer_id"] = reviewer_id
    ledger_append(directory, entry)
    try:
        record_stage_event(directory, stage, command, result, task=task,
                           decision_id=stage_decision_id)
    except Exception as exc:  # 事件账本坏了不许顶掉裁决，但也不许装作没发生
        log(directory, "event log failed: %s" % exc)
    return result


# ── D5：评审身份机械校验（2026-11-24 加）────────────────────────────────────
# 以前「评审席与实现器是否真由不同模型/供应商执行」只靠卡片配置约定，无机械验证；
# `--model X` 这类参数实测可能被静默忽略（不报错、内容正常、实际换了档）。D5 做三件事：
#   ① MODEL= 首行自证（opt-in，由卡片字段 require_model_selfreport 控制）
#   ② reviewer 与 sailor 的 (provider, model) 二元组必须不同源
#   ③ 放行判据写死 ≥2/3 有效通过票；平票/缺票/身份不符/同源自评一律不放行
#
# ⚠️ 身份自证是**弱证据，不是强身份证明**：`MODEL=` 由模型自己写出，模型可以撒谎，
#    它只能配合行为指纹拦「派发说了 X、实际跑的是 Y」这类换模型事故。
#    ⛔ 任何场合不得声称「已验证身份」——本件只提供可审计的票面记录与机械判据。
MODEL_SELFREPORT_RE = re.compile(r"^MODEL=(\S+)\s*$")


def model_pair(entry):
    """把 {"provider":..., "model":...} 归一成二元组；不合法返回 None（⛔ 不猜、不兜底）。"""
    if not isinstance(entry, dict):
        return None
    provider = str(entry.get("provider") or "").strip()
    model = str(entry.get("model") or "").strip()
    if not provider or not model:
        return None
    return (provider, model)


def parse_model_selfreport(output):
    """读评审输出首行的 `MODEL=<provider/model>` 自报；没有返回 None。

    看的是**第一个非空行**（容忍开头空行），格式不匹配即视为没自报——
    ⛔ 不全文搜索：自报必须是首行约定，夹在正文中间的 MODEL= 不算数。
    """
    if not output:
        return None
    for line in output.splitlines():
        if not line.strip():
            continue
        found = MODEL_SELFREPORT_RE.match(line.strip())
        return found.group(1) if found else None
    return None


def review_decision_block(decision):
    """把纯内核的阻塞事实投影成可读停因；不另判一次是否可修复。"""
    if not decision or decision.get("passed") or decision.get("outcome") in {
            "review_waived", "advisory_ready"}:
        return None
    outcome = decision["outcome"]
    details = {
        "evidence_drift": "评审票对应的内容已变化；先恢复稳定证据，不触发实现器修复",
        "review_identity_mismatch": "评审身份或独立性不符；先修正评审席，不触发实现器修复",
        "waiting_host_signature": "宿主尚未签字；只递票，不替人判，也不触发实现器修复",
        "reviewer_unavailable": "评审通道未完成有效评审；先恢复通道，不触发实现器修复",
        "review_model_mismatch": "评审模型自报与声明不符；先修正评审席，不触发实现器修复",
        "review_invalid": "评审票无效或无法归属；先修复评审通道，不触发实现器修复",
        "review_evidence_incomplete": "评审证据不完整；先补齐证据，不触发实现器修复",
        "review_quorum_not_reached": "没有达到有效评审 quorum；不触发实现器修复",
        "review_not_unanimous_same_vendor": "同厂商评审席未全票一致；保留具体分歧，不按跨厂商多数放行",
        "review_tie": "有效评审票未达到通过门槛，也没有实质 fail；不触发实现器修复",
    }
    failure = decision.get("failure")
    return {
        "kind": outcome,
        "reason": decision.get("blocked_reason") or outcome,
        "detail": failure["detail"] if failure else details.get(outcome, "评审未放行"),
        "outcome": outcome,
        "next_owner": decision.get("next_owner"),
        "required_evidence": decision.get("required_evidence") or [],
        "policy_version": decision.get("policy_version"),
    }


def review_decision_stop(decision):
    if not decision or decision.get("passed") or decision.get("outcome") in {
            "review_waived", "advisory_ready"}:
        return None
    outcome = decision["outcome"]
    if outcome in {"review_invalid", "review_quorum_not_reached", "review_tie"}:
        return review_vote_stop_reason(
            decision.get("vote_states") or decision.get("votes") or [])
    if outcome == "substantive_fail":
        return "reviews_vote"
    return decision.get("blocked_reason") or outcome


def classify_review_block(*vote_sets):
    """兼容旧调用方；裁决仍由 review_policy 纯内核做出。"""
    votes = []
    for vote_set in vote_sets:
        if isinstance(vote_set, dict):
            votes.extend(vote_set.get("votes") or [])
        elif isinstance(vote_set, list):
            votes.extend(v for v in vote_set if isinstance(v, dict))
    decision = review_policy.decide_review(votes, approval_policy="majority")
    return review_decision_block(decision)


def review_run_identity(task, episode):
    identity = runtime_policy.new_run_identity(
        task["id"], episode, launch_id=os.environ.get("AURORA_LAUNCH_ID") or None)
    identity["episode"] = identity["episode_id"]
    return identity


def attach_decision_identity(decision, task, stage, evidence_fingerprint=None):
    identity = task.get("current_run")
    if not isinstance(identity, dict) or not identity.get("attempt_id"):
        identity = runtime_policy.new_run_identity(task["id"], 1)
    decision.update(runtime_policy.event_identity(
        identity,
        kind="review_decision",
        stage=stage,
        evidence_bundle_hash=evidence_fingerprint,
    ))
    return decision


def write_result_draft(directory, task, identity, attempt, implementation, build_result,
                       test_result, goal_result, goal_status, changes, violations):
    facts = {
        "task_id": task["id"], "run_id": identity["run_id"], "episode": identity["episode"],
        "started_at": identity.get("started_at"), "attempt": attempt, "phase": "pre_review",
        "build": {"exit": build_result.get("exit"), "ok": bool(build_result.get("ok"))},
        "test": {"exit": test_result.get("exit"), "ok": bool(test_result.get("ok"))},
        "goal": {"status": goal_status, "exit": (goal_result or {}).get("exit")},
        "implementation": {"source": implementation.get("source") or "sailor",
                           "skipped": bool(implementation.get("skipped")),
                           "host_declared": bool(implementation.get("source") == "host")},
        "changes": changes, "violations": violations,
    }
    lines = ["# 天明渡航次事实草案（评审前）", "",
             "<!-- AURORA_MACHINE_FACTS", json.dumps(facts, ensure_ascii=False, sort_keys=True),
             "AURORA_MACHINE_FACTS -->", "",
             f"- Task: `{task['id']}`", f"- Run: `{identity['run_id']}`",
             f"- Episode: `{identity['episode']}`", f"- Attempt: `{attempt}`",
             f"- Build: {'PASS' if build_result.get('ok') else 'FAIL'}",
             f"- Test: {'PASS' if test_result.get('ok') else 'FAIL'}",
             f"- Goal: `{goal_status}`", f"- Changes: {len(changes)}",
             f"- Violations: {len(violations)}", "",
             "> 本轮评审前的机器事实；最终结论在评审后生成。实现器交接单是宿主声明，不冒充机器事实。"]
    path = Path(directory) / "evidence" / "result.draft.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return facts


def waiting_host_summary(directory, task, vote_set, cwd=None):
    """首见宿主待签字就给出可据以签字的简报；证据不足写 unknown。"""
    draft_path = Path(directory) / "evidence" / "result.draft.md"
    facts = {}
    try:
        text = draft_path.read_text(encoding="utf-8")
        block = text.split("<!-- AURORA_MACHINE_FACTS\n", 1)[1].split("\nAURORA_MACHINE_FACTS -->", 1)[0]
        facts = json.loads(block)
    except (OSError, ValueError, IndexError):
        facts = {}
    identity = task.get("current_run") or {}
    if facts and (facts.get("task_id") != task["id"]
                  or (identity.get("run_id") and facts.get("run_id") != identity["run_id"])):
        facts = {}
    changes = facts.get("changes") or []
    build = facts.get("build") or {}
    test = facts.get("test") or {}
    goal = facts.get("goal") or {}
    def gate(value, ok_key="ok"):
        return "PASS" if value.get(ok_key) is True else "UNKNOWN"
    lines = ["── 等待宿主签字 · 交付简报 ──",
             "航次  %s（%s）" % (task["id"], task.get("voyage_code") or "未编号"),
             "任务  %s" % str(task.get("description") or task.get("name") or task["id"]).split("。")[0][:160],
             "机器闸  build=%s test=%s goal=%s" % (gate(build), gate(test), goal.get("status", "UNKNOWN")),
             "改动  %s" % (("%d 个文件" % len(changes)) if facts else "UNKNOWN（本轮事实草案缺失）")]
    for path in changes[:12]:
        lines.append("      · %s" % path)
    if len(changes) > 12:
        lines.append("      · …另有 %d 个" % (len(changes) - 12))
    votes = (vote_set or {}).get("votes") or []
    for vote in votes:
        lines.append("评审  %s：%s（%s）" % (vote.get("reviewer_id"), vote.get("verdict"),
                                             vote.get("reason") or vote.get("status") or "无说明"))
    lines.append("未判  宿主尚未逐条核验收语义；未签字＝不通过，⛔ 不触发实现器修复")
    gaps = task.get("known_gaps") or []
    if gaps:
        lines.append("缺口  %d 条：%s" % (len(gaps), "；".join(str(x)[:100] for x in gaps[:3])))
    lines.append("证据  evidence/result.draft.md · evidence/ledger.jsonl · evidence/waiting.md")
    script = Path(__file__).resolve()
    repo_arg = shlex.quote(str(Path(directory).parents[2]))
    task_arg = shlex.quote(task["id"])
    host_seat = shlex.quote(str(script.with_name("host_seat.py")))
    cli = f"python3 {shlex.quote(str(script))} --repo {repo_arg}"
    lines.append(f"签字  AURORA_REPO={repo_arg} AURORA_TASK_ID={task_arg} python3 {host_seat} --role captain "
                 "--reviewer-id captain-host --sign pass --reason \"逐条核过验收与证据\"")
    lines.append(f"续跑  {cli} run --task {task_arg} --resume")
    lines.append(f"提交  AURORA_MANUAL_COMMIT=1 {cli} commit --task {task_arg} --yes"
                 "  # 默认接入正本；--no-land 可只留分支")
    report = "\n".join(lines)
    try:
        (Path(directory) / "evidence" / "waiting.md").write_text(report + "\n", encoding="utf-8")
    except OSError:
        pass
    print(report, file=sys.stderr, flush=True)
    return report


def emit_waiting_host_summary(directory, task, vote_set):
    marker = Path(directory) / "evidence" / "waiting.notified.json"
    fingerprint = (vote_set or {}).get("evidence_fingerprint")
    identity = task.get("current_run") or {}
    key = {"run_id": identity.get("run_id"), "episode": identity.get("episode"),
           "evidence_fingerprint": fingerprint}
    try:
        if marker.is_file() and read_json(marker) == key:
            return
    except (OSError, ValueError):
        pass
    waiting_host_summary(directory, task, vote_set)
    try:
        write_json(marker, key)
        strait_notify(Path(directory).parents[2], task, "reviewing",
                      reason="waiting_host_signature", force=True,
                      event="waiting_host_signature",
                      detail="交付简报已落 evidence/waiting.md")
    except Exception:
        pass


def review_evidence_fingerprint(directory, task, cwd):
    draft = Path(directory) / "evidence" / "result.draft.md"
    draft_bytes = draft.read_bytes() if draft.is_file() else b""
    payload = {"worktree": worktree_fingerprint(cwd), "acceptance": acceptance_fingerprint(task),
               "draft": hashlib.sha256(draft_bytes).hexdigest(), "goal_check": task.get("goal_check")}
    return "sha256:" + hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def review_contract_hash(task, stage):
    contracts = []
    for command in task.get("review_commands") or []:
        try:
            tokens = shlex.split(str(command))
        except ValueError:
            tokens = str(command).split()
        name = ""
        for token in tokens:
            candidate = Path(token).name
            if candidate not in {"host_seat.py", "review_bridge.py"}:
                continue
            script = Path(token).expanduser()
            if not script.is_absolute():
                script = Path.cwd() / script
            if script.resolve() == Path(__file__).resolve().with_name(candidate):
                name = candidate
                break
        if name == "host_seat.py":
            contracts.append("host-seat:v1")
        elif name == "review_bridge.py":
            contracts.append("review-bridge:v2-machine-facts")
        else:
            contracts.append("custom:" + stage + ":" + str(command))
    payload = {"reviewers": task.get("reviewer_ids"), "commands": task.get("review_commands"),
               "contracts": contracts, "reviewer_models": task.get("reviewer_models"),
               "require_model_selfreport": bool(task.get("require_model_selfreport")),
               "independence_policy": task.get("independence_policy")}
    return "sha256:" + hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def can_reuse_review_votes(vote_set, stage, evidence_fp, contract):
    if not isinstance(vote_set, dict) or vote_set.get("evidence_fingerprint") != evidence_fp:
        return False
    if vote_set.get("prompt_contract") != contract:
        return False
    if stage == "review" and vote_set.get("stage") == "acceptance_review":
        return True
    return vote_set.get("stage") == stage


def reuse_review_stage(vote_set, stage):
    reused = dict(vote_set)
    reused["stage"] = stage
    reused["reused_from"] = vote_set.get("stage")
    reused["votes"] = [dict(vote, stage=stage, reused_from=vote_set.get("stage"))
                       for vote in vote_set.get("votes") or []]
    reused["ledger_votes"] = [dict(vote, stage=stage, reused_from=vote_set.get("stage"))
                              for vote in vote_set.get("ledger_votes") or []]
    return reused


def run_review_votes(directory, task, stage, cwd, deadline=None, evidence_fp=None, contract=None):
    """跑评审席并做身份机械校验（D5），只认真实可核的票。

    「有效」＝ 票面 reviewer_id 与注册一致 **且** 身份校验（②不同源）通过
            **且** 自报匹配（①，若启用）。
    放行判据（③）：pass_count * 3 >= valid_total * 2（≥2/3），且 valid_total 必须
    等于注册席位数（缺票不算有效票）。平票、缺票、身份不符、同源自评一律不放行，
    blocked_reason 四种情形各不相同，⛔ 不许一句通用话盖住。

    返回里带 `ledger_votes`：每票的 reviewer_id/verdict/valid/reason/provider/model/
    selfreported_model/at，由调用方（run_task）并进预算账本 review_votes 数组落盘，
    ⛔ 不能只在内存里聚合——人要看得到每一票为什么算/不算。
    """
    reviewers = task["reviewer_ids"]
    reviewer_models = task.get("reviewer_models") or []
    sailor_pair = model_pair(task.get("sailor_model"))
    require_selfreport = bool(task.get("require_model_selfreport"))
    identity_active = bool(reviewer_models) and sailor_pair is not None
    # 独立性档位（1.13.0 加）：只看这一处，⛔ 别在别处另判一遍。
    policy = task.get("independence_policy", "cross_vendor")
    advisory = policy == "single_model_serial"
    votes = []
    for index, (reviewer_id, command) in enumerate(zip(reviewers, task["review_commands"])):
        expected = model_pair(reviewer_models[index]) if index < len(reviewer_models) else None
        extra_env = {"AURORA_REVIEWER_ID": reviewer_id}
        if require_selfreport and expected:
            # ①：把期望的 provider/model 二元组传进命令侧，要求首行 MODEL= 自证。
            extra_env["AURORA_REQUIRE_MODEL_SELFREPORT"] = "1"
            extra_env["AURORA_EXPECTED_MODEL"] = f"{expected[0]}/{expected[1]}"
        result = run_stage_command(
            directory, task, stage, command, cwd, counts_toward_ready=True,
            deadline=deadline,
            extra_env=extra_env,
            reviewer_id=reviewer_id,
        )
        parsed = review_policy.normalize_vote(
            {
                "reviewer_id": reviewer_id,
                "verdict": None,
                "reason": None,
                "status": None,
                "output": result.get("output"),
                "result": result,
                "evidence_fingerprint": evidence_fp,
                "selfreported_model": parse_model_selfreport(result.get("output")),
                "independence": ("same_vendor" if identity_active and expected == sailor_pair
                                 else "cross_vendor" if identity_active else "undeclared"),
            },
            reviewer_ids=reviewers,
            expected_reviewer_id=reviewer_id,
            expected_model=expected,
            sailor_model=task.get("sailor_model"),
            require_model_selfreport=require_selfreport,
            independence_policy=policy,
            advisory=advisory,
            current_evidence_fingerprint=evidence_fp,
        )
        response_reason = None
        response_status = None
        for line in reversed((result.get("output") or "").splitlines()):
            if not line.strip().startswith("{"):
                continue
            try:
                response = json.loads(line)
            except json.JSONDecodeError:
                break
            if isinstance(response, dict):
                response_status = response.get("status")
                response_reason = response.get("reason")
            break
        if response_status in {"waiting_host_signature", "invalid_host_signature",
                               "reviewer_unavailable", "review_invalid"}:
            parsed = review_policy.normalize_vote(
                dict(parsed, status=response_status, reason=response_reason),
                reviewer_ids=reviewers,
                expected_reviewer_id=reviewer_id,
                expected_model=expected,
                sailor_model=task.get("sailor_model"),
                require_model_selfreport=require_selfreport,
                independence_policy=policy,
                advisory=advisory,
                current_evidence_fingerprint=evidence_fp,
            )
        channel = parsed["channel"]
        if channel == "timeout":
            diagnostic_reason = "reviewer_timeout"
        elif channel in {"reviewer_unavailable", "command_failed", "permission", "network",
                         "401", "403", "429", "500", "502", "503", "504", "408"}:
            diagnostic_reason = channel
        elif parsed["identity"] == "same_source":
            diagnostic_reason = "same_source_as_sailor"
        elif parsed["identity"] in {"model_mismatch", "model_not_reported", "reviewer_mismatch"}:
            diagnostic_reason = parsed["identity"]
        elif response_status:
            diagnostic_reason = response_status
        else:
            diagnostic_reason = response_reason or parsed["contract"]
        parsed.update({
            "command": command,
            "stage": stage,
            "evidence_fingerprint": evidence_fp,
            "prompt_contract": contract,
            "reason": diagnostic_reason if not parsed["valid"] else response_reason,
            "status": response_status,
            "provider": expected[0] if expected else None,
            "model": expected[1] if expected else None,
            "result": result,
        })
        votes.append(parsed)
        if parsed["verdict"] == "waiting_host_signature" or parsed["status"] == "waiting_host_signature":
            emit_waiting_host_summary(directory, task, {"votes": votes, "evidence_fingerprint": evidence_fp})
    decision = review_policy.decide_review(
        votes,
        registered_reviewers=reviewers,
        approval_policy=task.get("approval_policy", "legacy_all"),
        advisory=advisory,
    )
    attach_decision_identity(decision, task, stage, evidence_fp)
    valid_total = decision["counts"]["valid_total"]
    pass_count = decision["counts"]["pass_count"]
    same_vendor_seats = sum(1 for vote in votes if vote["independence"] == "same_vendor")
    required_pass = decision["counts"]["required_pass"]
    blocked_reason = decision["blocked_reason"]
    ledger_votes = [{
        "at": utc_now(),
        "stage": stage,
        "reviewer_id": vote["reviewer_id"],
        "evidence_fingerprint": vote["evidence_fingerprint"],
        "prompt_contract": vote["prompt_contract"],
        "verdict": vote["verdict"],
        "valid": vote["valid"],
        "reason": vote["reason"],
        "status": vote["status"],
        "provider": vote["provider"],
        "model": vote["model"],
        "selfreported_model": vote["selfreported_model"],
        "independence": vote["independence"],
        "substantive": vote["substantive"],
        "channel": vote["channel"],
        "channel_error": vote["channel_error"],
        "contract": vote["contract"],
        "identity": vote["identity"],
        "evidence": vote["evidence"],
        "policy_version": vote["policy_version"],
    } for vote in votes]
    return {
        "stage": stage,
        "reviewer_ids": reviewers,
        "evidence_fingerprint": evidence_fp,
        "prompt_contract": contract,
        "votes": votes,
        "ledger_votes": ledger_votes,
        "quorum": len(reviewers),  # 注册席位（仅供参考）；放行看 valid_total 与 2/3 判据，⛔ 不是半数
        "registered_seats": len(reviewers),
        "valid_total": valid_total,
        "required_pass": required_pass,
        "pass_count": pass_count,
        "passed": decision["passed"],
        "blocked_reason": blocked_reason,
        "failure": decision["failure"],
        "outcome": decision["outcome"],
        "allowed_actions": decision["allowed_actions"],
        "next_owner": decision["next_owner"],
        "required_evidence": decision["required_evidence"],
        "repair_allowed": decision["repair_allowed"],
        "counts": decision["counts"],
        "policy_version": decision["policy_version"],
        "independence_policy": policy,
        # 这一卡的来源档位：advisory_single_model < same_vendor < cross_vendor 是「证据强度」，
        # ⛔ 不是「通过与否」——通过与否看 passed/blocked_reason。
        "independence": ("advisory_single_model" if advisory
                         else "same_vendor" if same_vendor_seats
                         else "cross_vendor" if identity_active else "undeclared"),
        "same_vendor_seats": same_vendor_seats,
        "advisory": advisory,
        "identity_check": "active" if identity_active else "skipped_no_model_declared",
        "selfreport": "enabled" if require_selfreport else "disabled",
    }


_REBASE_SKIPS = []   # 2026-12-01：被判「worktree 里没有」而保持主仓的路径，由调用方落日志
_REBASE_MISSING_TARGETS = []  # 2026-12-01：父目录在 worktree、文件尚未产出（= 本卡交付物）而改写的路径


def _rebase_to_worktree(command, repo, worktree):
    """把命令里写死的主仓绝对路径改写成 worktree 路径——**仅当该路径在 worktree 里存在**。

    为什么（2026-11-28 实测三次）：卡的验证与评审命令常写成
    `python3 ~/<库>/skills/天明渡Aurora/scripts/selftest.py`——
    那是**主仓**路径。卡跑在 worktree 里，于是「验的是主仓、改的是 worktree」：
      · worktree 里的改动没被自己的 selftest 验过；
      · 主仓一有别的会话改动（SKILL 502 行、quarantine 术语），卡就莫名其妙红。

    ⚠️ 2026-12-01 订正（61128VG 实测）：原版**无条件**改写。而 worktree 是稀疏检出，
    只捡 `allowed_paths` 涉及的子树——卡改的是 `cli-anything/*` 时，`skills/` 整个不在里边，
    改写后的评审脚本路径根本不存在 ⇒ `python3` 0.025 秒 exit 2 ⇒ 三席全 unknown
    ⇒ 判 `reviewer_unavailable`（看着像通道故障，其实是路径改写自杀）。
    现在：改写后路径存在才换；不存在就保持主仓那份，并把路径记进 `_REBASE_SKIPS`
    由调用方落一行日志（⛔ 不静默回退——静默会让人再查一遍这个坑）。

    判据：命令里指向**主仓**的绝对路径，跑的时候应该指向**被验的那棵树**；
    那棵树里没有的东西，用主仓的（它能跑，且不会因为「验不到」把票打成 unknown）。
    ⛔ 只改主仓前缀，不改别的绝对路径（`/usr/bin/python3`、`~/gitty/...` 一律不动）。
    ⛔ 命令里没有主仓路径时原样返回（相对路径由 cwd 解析，本来就对）。
    """
    if not command or not repo or not worktree:
        return command
    wt_s = str(Path(worktree).resolve()).rstrip("/")
    # 两种形态都试：命令里写的是哪一版就用哪一版（macOS 的 /var ↔ /private/var 是软链接，
    # 只认一种会在临时目录上整条不匹配——selftest 就踩了这个）。
    variants = []
    for base in (str(repo), str(Path(repo).resolve())):
        b = base.rstrip("/")
        if b and b not in variants:
            variants.append(b)
    out = command
    for repo_s in variants:
        if not repo_s or repo_s == wt_s:
            continue
        # 取主仓前缀之后的路径尾巴（到空白/引号/重定向/管道为止），拼成候选路径再判存在。
        pattern = re.compile(re.escape(repo_s) + r"(?=[/\s\"'<>|;&)]|$)[^\s\"'<>|;&)]*")

        def _swap(match, repo_s=repo_s):
            text = match.group(0)
            # 2026-12-01 四修：宿主席不是「验树的命令」，是「读人签的票」——
            # 它要读的是主仓 `.aurora/tasks/<id>/evidence/host-verdict.json` 与交接单。
            # 改写到 worktree 会拿到**旧版脚本**（worktree 是稀疏检出、脚本没跟着改），
            # 于是补过丁的签名校验在评审里根本不生效：票与树指纹一致也判 invalid
            # （VA 61128VA 第六、七轮实测两次，全是「run_id 不符」）。
            # 装置脚本本身不重写：宿主席读人签的票、评审桥拼证据包，都不是「被测的树」，
            # 改写到 worktree 只会拿到稀疏检出里的旧版脚本（VA 实测：补丁不生效、票面 0/8）。
            if any(marker in text for marker in ("host_seat.py", "review_bridge.py")):
                return text
            # worktree 就开在主仓里（`.aurora/worktrees/<id>`），第二轮形态匹配会把**已改写**
            # 的 worktree 路径再当成主仓路径改一次——候选必然不存在，白记一条假跳过。
            if text.startswith(wt_s):
                return text
            candidate = wt_s + text[len(repo_s):]
            if os.path.exists(candidate):
                return candidate
            # ⚠️ 2026-12-01 订正（61128VA 实测）：只按「目标文件存在」判，会把**本卡要产出的
            # 新文件**判成「不在 worktree」。卡写 goal_check 指向
            # `…/internal-reviews/mutual-learning-2026-11-28.md`——这份账是实现器的**交付物**，
            # 动手之前当然不存在；于是改写被跳过、goal 验的还是主仓，goal 永远红（实测：
            # worktree 里两份账齐、287 行明细账齐，goal 仍 fail）。这不是「路径不在稀疏范围」，
            # 而是「父目录在、文件本来就还没写」。
            # 判据改为：**父目录在 worktree 里就改**（说明这块子树是检出过来的，验就该验这棵树；
            # 文件缺＝真没交付，红是诚实的红）；父目录都不在，才是稀疏没捡到，保持主仓。
            parent = os.path.dirname(candidate)
            if os.path.isdir(parent):
                if text not in _REBASE_MISSING_TARGETS:
                    _REBASE_MISSING_TARGETS.append(text)
                return candidate
            if text not in _REBASE_SKIPS:
                _REBASE_SKIPS.append(text)
            return text

        out = pattern.sub(_swap, out)
    return out

def stage_env(task, stage, directory=None):
    """把阶段身份传给外部命令（magpie 等网关/CLI 的接口位）。

    命令可用 $AURORA_STAGE 判断自己在哪一阶段、$AURORA_MODEL_GROUP 取卡上声明的路由组。
    本件不读、不校验、不解释这些值——只提供名字，怎么用由命令侧决定。

    `$AURORA_FORBIDDEN`（2026-11-24 加）：卡上 `forbidden` 的原样拼接（一条一行）。
    它回答的是「方向偏了」那一半——换目录／加依赖／换域名／换字体这类**选择**，
    ⛔ 本件不检测，只把人的禁令递到实现器和评审命令手里，由它自己遵守／自己判。
    """
    env = dict(os.environ)
    env["AURORA_TASK_ID"] = str(task["id"])
    env["AURORA_ENGINE_PID"] = str(os.getpid())
    # 2026-11-27 加（github-l4st-account-refit-p1 十连 abstain 的根因）：
    # 当卡的 allowed_paths 全在 --repo **之外**（本卡：目标仓 ~/gitty/L4ST-afk，
    # 主仓 ~/<库>），评审命令按卡上要求 cd 到目标仓再跑 ⇒ cwd 里没有 .aurora/，
    # 上溯五层也到不了主仓 ⇒ review_bridge.task_dir() 返回 None ⇒ evidence 段整个为空
    # ⇒ 评审席连判十次「闸门运行证据仍为空」，而 gates.txt 明明在 evidence/ 里。
    # 修法：把主仓路径显式递给命令侧（review_bridge 读 AURORA_REPO 定位 .aurora/tasks）。
    # ⛔ 只递路径，不改变任何裁决逻辑。
    # `directory` 是卡的运行目录 `<主仓>/.aurora/tasks/<id>`，上溯三层即主仓。
    if directory is not None:
        try:
            _d = Path(directory).resolve()
            for _base in [_d, *islice(_d.parents, 4)]:
                if (_base / ".aurora").is_dir():
                    env["AURORA_REPO"] = str(_base)
                    break
        except Exception:  # noqa: BLE001
            pass
    env["AURORA_STAGE"] = str(stage)
    if directory is not None:
        try:
            _plan = json.loads((Path(directory) / "plan.json").read_text(encoding="utf-8"))
            env["AURORA_PLAN"] = json.dumps(_plan, ensure_ascii=False)
            env["AURORA_PLAN_VERSION"] = str(_plan.get("version") or 1)
        except (OSError, ValueError):
            pass
    current_run = task.get("current_run") or {}
    if current_run.get("run_id"):
        env["AURORA_RUN_ID"] = str(current_run["run_id"])
        env["AURORA_EPISODE"] = str(current_run.get("episode") or current_run.get("episode_id") or "")
        env["AURORA_RUN_STARTED_AT"] = str(current_run.get("started_at") or "")
    if current_run.get("launch_id"):
        env["AURORA_LAUNCH_ID"] = str(current_run["launch_id"])
    if current_run.get("attempt_id"):
        env["AURORA_ATTEMPT_ID"] = str(current_run["attempt_id"])
    if current_run.get("policy_version"):
        env["AURORA_POLICY_VERSION"] = str(current_run["policy_version"])
    # 2026-11-28 加：把被验的那棵树也递下去。命令侧要「测 worktree 而不是主仓」时
    # 可以直接用 ${AURORA_WORKTREE}，⛔ 不用自己从 cwd 上溯猜。
    if directory is not None:
        try:
            _rec = Path(directory) / "task.json"
            if _rec.is_file():
                _wt = (json.loads(_rec.read_text(encoding="utf-8")) or {}).get("worktree")
                if _wt:
                    env["AURORA_WORKTREE"] = str(_wt)
        except (OSError, ValueError):
            pass
    if task.get("model_group"):
        env["AURORA_MODEL_GROUP"] = str(task["model_group"])
    if task.get("forbidden"):
        env["AURORA_FORBIDDEN"] = "\n".join(str(item) for item in task["forbidden"])
    # 技能连锁（1.30.11）：一行一件 `名字｜路径｜关系｜为什么`。⛔ 不塞正文——
    # 本件只递位置，读哪卷、读多少由实现器自己定。
    if task.get("skills"):
        env["AURORA_SKILLS"] = skillchain.env_lines(task["skills"])
    # 来源游标（2026-11-25 加，E 批）：把「各来源读到哪」以 JSON 递给命令，
    # 由命令决定从哪个位置续读。⛔ 本件不替它读、也不解释游标格式。
    if directory is not None:
        sources = resolve_sources(task, directory)
        if sources:
            env["AURORA_SOURCES"] = json.dumps(sources, ensure_ascii=False, sort_keys=True)
    return env


# 回显单行上限（2026-11-25）：`run --json` 会把整个上下文吐成一行几千字，
# 原样回显会把屏幕刷成墙、航海日志反而看不见。缓冲区仍留全文，只截显示。
ECHO_LINE_MAX = 400
# JSON 结构行的判定（1.22.0）：`--json` 输出里绝大多数行是这种，回显它们没有信息量。
# ⛔ 只折叠「纯结构」行——带中文、带长文本、带 verdict/state 这类关键词的行一律照显。
_JSON_NOISE_RE = re.compile(r'^\s*(?:[\{\}\[\],]+|"[^"]{1,40}"\s*:\s*(?:[\d.\-]+|true|false|null|"[^"]{0,60}"|\[|\{)?,?)\s*$')


# 这几个键一出现就**必须照显**——它们是裁决与状态，正是人要看的东西。
# ⛔ 折叠它们等于把结论藏起来，比不折叠更糟。
_JSON_KEEP_KEYS = ("verdict", "state", "ok", "reason", "error", "status",
                   "pass", "fail", "abstain", "blocking", "exit")


# 第十层（2026-11-25 实测）：`contextSnapshot` 里的大内容字段会把航海日志整屏刷没。
# 实测一条 `"content"` 行 226,296 字、`"contentPreview"` 735 字，前缀 `│implement` 反复刷屏，
# 真正的进度行（resume/attempt/result）被埋掉——用户「看不到航海日志」的技术真相。
# 这些字段是**喂给模型的上下文**，不是模型说的话，也不是裁决 ⇒ 一律折叠。
_JSON_BULK_CONTENT_KEYS = (
    "content", "contentpreview", "prompt", "assistanttext", "contextsnapshot",
    "segments", "events", "messages", "systemprompt", "threadmessages",
    # 第十层补漏（2026-11-25 实跑）：skill 清单里每条 `description` 几百字，
    # 几十条连着刷屏，把 result 行又埋了。它也是喂给模型的上下文，不是裁决。
    "description", "body", "text", "value", "source", "snippet",
)


def _is_json_noise(line: str) -> bool:
    """这行是不是纯 JSON 结构或大块上下文（没有航海信息量）。"""
    if not line.strip():
        return True
    # ⛔ 先判大内容字段（按精确键名），再判长度——否则 22 万字的 content 行会
    # 因为「有中文／超长」被当成有话要说而原样回显。
    m = re.match(r'^\s*"([^"]+)"\s*:', line)
    if m and m.group(1).lower() in _JSON_BULK_CONTENT_KEYS:
        return True
    # ⛔ 按键名**精确**匹配，不做子串：`inputTokens` 里含 "ok"，子串匹配会误伤。
    if m and m.group(1).lower() in _JSON_KEEP_KEYS:       # 裁决/状态键 ⇒ 必显
        return False
    if len(line) > 120:          # 长行可能有内容，不折
        return False
    if any("\u4e00" <= ch <= "\u9fff" for ch in line):   # 有中文 ⇒ 可能有话，不折
        return False
    return bool(_JSON_NOISE_RE.match(line))


_REVIEWER_UNAVAILABLE_MARKERS = (
    "weekly limit reached", "daily limit reached", "rate limit",
    "model is busy", "quota exceeded", "insufficient quota",
    "unauthorized", "authentication failed", "401 unauthorized",
    "http 502", "502 bad gateway", "bad gateway",
    "model not found", "no model", "not available in your plan",
)


def _is_reviewer_unavailable(output: str) -> bool:
    """评审席没跑成（额度／鉴权／模型不可用）⇒ 不是它判了 fail。"""
    low = (output or "").lower()
    return any(marker in low for marker in _REVIEWER_UNAVAILABLE_MARKERS)


def extract_assistant_text(output):
    """从快照型执行器（`run --json`）的输出里抽出**模型正文**（`assistantText`）。

    **2026-11-25 实测（第六层）**：`run --json` 的顶层字段是
    `{ok, status, prompt, cwd, threadId, runId, durationMs, assistantText, events,
      segments, contextSnapshot, error}`——**模型说的话在 `assistantText`**，
    而 `contextSnapshot` 一个字段就占整个 JSON 的 96%（实测 147,897 / 200,714 字）。

    旧逻辑把整段 JSON 当「输出」截头留尾，于是头尾全落在 contextSnapshot 的
    lane 清单上，**评审正文一个字都进不了账本**。这不是截断策略的问题，
    是**根本没去打开装答案的那个字段**。

    返回 (正文, 说明)。不是这种信封就原样返回 (output, None)。
    """
    if not output:
        return output or "", None
    text = output.strip()
    # 只认「整段就是一个 JSON 对象」的情况；流式日志里夹的 JSON 片段不算。
    if not (text.startswith("{") and text.endswith("}")):
        return output, None
    try:
        data = json.loads(text)
    except ValueError:
        return output, None
    if not isinstance(data, dict):
        return output, None
    body = data.get("assistantText")
    if not isinstance(body, str) or not body.strip():
        # 没有正文时，至少把 error 捞出来——⛔ 别让人对着空账本猜。
        err = data.get("error")
        if isinstance(err, str) and err.strip():
            return "（无 assistantText）error: " + err.strip(), "error_only"
        return output, "no_assistant_text"
    return body, "assistant_text"


def smart_keep(text, limit=8000):
    """截长输出：**头尾都留**，⛔ 不只留尾。

    2026-11-25 实测踩到：`run --json` 的输出顺序是「正文在前、contextSnapshot 在后」，
    而旧版 `output[-8000:]` 只留尾部 ⇒ 评审席说了什么被 contextSnapshot 整段挤掉，
    账本里只剩 token 统计。**评审的理由比它的 token 数重要得多。**

    规则：总长 ≤ limit 原样返回；否则头留 60%、尾留 40%，中间插一行说明截了多少字。
    ⛔ 尾部仍要留，因为退出码、末行 JSON、错误栈都在尾部。
    """
    if not text or len(text) <= limit:
        return text or ""
    head_n = int(limit * 0.6)
    tail_n = limit - head_n
    dropped = len(text) - head_n - tail_n
    return (text[:head_n]
            + f"\n…（中间截掉 {dropped} 字）…\n"
            + text[-tail_n:])


def finish_output(raw, limit=8000):
    """收尾：**先抽正文，再截断**（2026-11-25 第七层）。

    `run_command` 原来直接 `smart_keep("".join(buf), keep)`——于是 JSON 信封在
    抽取之前就被截断了，`extract_assistant_text` 拿到的是一段残片，`json.loads`
    必然失败，正文永远抽不出来。**抽取必须发生在截断之前**：先按字段取到答案，
    再决定这段答案要不要截。顺序反了，两层修复互相抵消。

    返回 (要落账的文本, 原始文本或 None, 抽取方式或 None)。
    """
    body, how = extract_assistant_text(raw)
    if how:
        return smart_keep(body, limit), smart_keep(raw, limit * 4), how
    return smart_keep(raw, limit), None, None


def run_command(command, cwd, timeout, env=None, echo=None, label=None, directory=None,
                *, heartbeat_directory=None):
    """跑一条命令，**边跑边回显**，跑完返回尾部输出。

    **2026-11-25 重写（用户令）**：旧版用 `proc.communicate(timeout=...)`，那是**全程阻塞**——
    子进程的输出被 PIPE 吞住，直到进程结束才一次性返回。实测后果：评审席跑 300 秒，
    屏幕上 300 秒一个字都没有，人以为卡死了。日志写进文件不等于「看得见」。

    现在改成流式：起一个读线程逐行读，每行立刻打到 `echo`（默认 stderr），
    同时攒进缓冲区（只留尾部 8000 字，⛔ 不无限涨）。

    ⛔ 为什么用线程而不是 select：Windows 上 select 不能用于管道（本仓要跨平台）。
    ⛔ 为什么回显到 stderr：`--json` 的 stdout 要留给机器读的 JSON。

    `echo` 传 None 时按 `AURORA_ECHO` 环境变量决定（默认开）；传 False 可关。
    `heartbeat_directory` 可只接收心跳，不镜像子进程正文；通常心跳和正文同写 `directory`。
    """
    started = time.monotonic()
    proc = None

    # 回显开关：显式参数 > 环境变量 > 默认开
    if echo is None:
        echo = (os.environ.get("AURORA_ECHO") or "1").strip().lower() not in {
            "0", "false", "no", "off"}
    echo_stream = sys.stderr

    buf = []          # 先全留；超过 FULL_KEEP_MAX 才滚动丢头
    output_lines = 0
    buf_chars = 0
    keep = 8000
    # ⛔ 第八层（2026-11-25 实测）：旧版 `while buf_chars > keep * 2` 从**头部**丢，
    # 于是 200 KB 的 JSON 信封进缓冲区时，开头 `{"ok": ...` 早被扔了，剩下的是从
    # `"contentPreview"` 起头的残片 ⇒ `json.loads` 必然失败 ⇒ 正文永远抽不出来。
    # **抽取再早也没用：信封的开头已经不在手里了。**
    # 现在：上限放到 8 MB（`run --json` 实测 200 KB 量级，装得下），
    # 只有真超了才丢头，并把丢了多少字记下来（⛔ 不静默丢）。
    FULL_KEEP_MAX = 8_000_000
    dropped_head = [0]
    # 心跳用的共享状态：last＝最后一次有输出的时刻；done＝主线程收工
    state_ref = {"last": time.monotonic(), "done": False, "started": started,
                 "timeout": timeout, "lines": 0}

    def _append(chunk: str) -> None:
        nonlocal buf_chars
        buf.append(chunk)
        buf_chars += len(chunk)
        while buf_chars > FULL_KEEP_MAX and len(buf) > 1:
            gone = buf.pop(0)
            buf_chars -= len(gone)
            dropped_head[0] += len(gone)

    def _pump(stream) -> None:
        """读线程：逐行读、逐行回显、逐行攒。"""
        nonlocal output_lines
        try:
            for line in iter(stream.readline, ""):
                state_ref["last"] = time.monotonic()   # 有输出 ⇒ 重置静默计时
                state_ref["lines"] = state_ref.get("lines", 0) + 1
                output_lines += 1
                _append(line)
                if echo:
                    # 前缀让人一眼看出这行是子进程说的，不是 aurora 自己说的
                    prefix = f"    │ " if label is None else f"    │{label} "
                    # ⛔ 单行截断（2026-11-25 实测）：`run --json` 会把整个上下文
                    # （含 system prompt）吐成一行几千字。原样回显会把屏幕刷成墙，
                    # 航海日志反而看不见了。缓冲区仍留全文，只截显示。
                    shown = line.rstrip("\n")
                    if len(shown) > ECHO_LINE_MAX:
                        shown = shown[:ECHO_LINE_MAX] + f" …（本行共 {len(shown)} 字）"
                    # ⛔ JSON 结构行折叠（2026-11-25 第二次实测）：`--json` 的输出是
                    # 几百行 `  "key": value,` / `    {` / `    },`。逐行回显等于把
                    # token 账目当航海日志倒给用户——那不是「看得见」，是「看不见重点」。
                    # 做法：纯结构行（只有括号/键值/逗号）只计数，攒到 20 行或遇到
                    # 有内容的行时，报一句「（以上 N 行结构略）」。
                    if _is_json_noise(shown):
                        state_ref["noise"] = state_ref.get("noise", 0) + 1
                        if state_ref["noise"] % 20 == 0:
                            try:
                                echo_stream.write(
                                    f"{prefix}…（已略 {state_ref['noise']} 行 JSON 结构）\n")
                                echo_stream.flush()
                            except (BrokenPipeError, ValueError):
                                pass
                        continue
                    noise = state_ref.pop("noise", 0)
                    if noise:
                        try:
                            echo_stream.write(f"{prefix}…（以上 {noise} 行 JSON 结构已略）\n")
                            echo_stream.flush()
                        except (BrokenPipeError, ValueError):
                            pass
                    try:
                        echo_stream.write(prefix + shown + "\n")
                        echo_stream.flush()
                    except (BrokenPipeError, ValueError):
                        pass
                # 航海日志镜像（2026-11-29 教师令：400+s 一条都没有 ⇒ 颗粒度太粗）：
                # 子进程每行也进 loop.log／loop.jsonl，否则 GUI harness 吞 stderr 时
                # 日志全黑、只能靠 150s 一条的心跳撑场面。⛔ 全文进缓冲不变，
                # 镜像走单行截断＋JSON 噪声折叠（每 20 行记一句），日志不被刷成墙。
                if directory is not None:
                    try:
                        log(Path(directory), f"│{label or ''} {shown[:ECHO_LINE_MAX]}")
                    except Exception:  # noqa: BLE001
                        pass  # 日志写不进去不该让整张卡报废
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    child_env = _command_env(command, env)
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=child_env,
            start_new_session=True,
            bufsize=1,          # 行缓冲：不然 readline 会攒一大块才吐
        )
        reader = threading.Thread(target=_pump, args=(proc.stdout,), daemon=True)
        reader.start()
        # 心跳（1.22.0）：子进程几十秒不吐字时，屏幕不能是死的。
        # ⛔ 只在 echo 开时起——关掉回显就是给脚本用的，不该混进风景。
        if echo:
            task_log_dir = heartbeat_directory if heartbeat_directory is not None else directory
            state_ref["dir"] = task_log_dir
            threading.Thread(
                target=_heartbeat,
                args=(state_ref, label, _record_getter(task_log_dir)),
                daemon=True,
            ).start()
        # 轮询等：每 0.5s 看一眼「子进程还吐字吗」。静默超 AURORA_SILENCE_KILL 就先收工，
        # ⛔ 不再干等 timeout_seconds（实测 30 分钟零输出，人只能陪站）。
        kill_after = _silence_kill(command)
        # 空转判死（2026-12-01）：缓冲型通道的 stdout 静默是常态，但「三样物证全静止」
        # 就不是慢而是死了。⛔ 与静默判死是两条独立的闸，谁先命中谁收工。
        stall_after = _stall_kill(command)
        stall_state = {"last": time.monotonic(), "cpu": None, "sig": None,
                       "next": time.monotonic() + PROGRESS_SAMPLE}
        stalled_for = None
        watch_deadline = time.monotonic() + timeout
        timed_out = False
        silenced_for = None
        while True:
            try:
                proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                idle = now - state_ref.get("last", now)
                if kill_after > 0 and idle >= kill_after:
                    silenced_for = idle
                    break
                if stall_after > 0 and now >= stall_state["next"]:
                    stall_state["next"] = now + PROGRESS_SAMPLE
                    _moved = False
                    if idle < PROGRESS_SAMPLE:          # stdout 有新字节
                        _moved = True
                    _cpu = _proc_group_cpu(proc.pid)
                    if stall_state["cpu"] is None:
                        _moved = True                   # 第一次采样只立基线，⛔ 别拿它判死
                    elif _cpu is not None and _cpu - stall_state["cpu"] > 0.2:
                        _moved = True
                    stall_state["cpu"] = _cpu
                    _sig = _tree_sig(cwd)
                    if stall_state["sig"] is None:
                        _moved = True                   # 同上：基线那一拍不算静止
                    elif _sig is not None and _sig != stall_state["sig"]:
                        _moved = True
                    stall_state["sig"] = _sig
                    if _moved:
                        stall_state["last"] = now
                    elif now - stall_state["last"] >= stall_after:
                        stalled_for = now - stall_state["last"]
                        break
                if now >= watch_deadline:
                    timed_out = True
                    break
        if timed_out or silenced_for is not None or stalled_for is not None:
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                # ⛔ 宽限从 5s 收到 0.6s（2026-11-26 实测）：宽限期内父进程若只是「收不到
                # 退场」，孙进程还在跑——自检里那个孙进程 1.5s 就落盘，5s 宽限足够它写完。
                # 0.6s 足够让守规矩的进程体面退场，又不给赖着的子孙留出干活的时间。
                try:
                    proc.wait(timeout=0.6)
                except subprocess.TimeoutExpired:
                    pass
                # ⛔ 2026-11-26 实测（macOS + Python 3.14）：父进程被 SIGTERM 收掉后
                # 它拉起的孙进程仍留在同一个进程组里——只在「父还活着」时才补 SIGKILL
                # 会漏杀，孙进程继续跑（自检 `timeout terminates descendants` 变红）。
                # 所以不管父退没退，都对**整个进程组**再补一发 SIGKILL：组已空时
                # killpg 抛 ProcessLookupError，正好忽略。
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            state_ref["done"] = True
            reader.join(timeout=2)
            if stalled_for is not None:
                head = (f"stall_timeout: 子进程 {_human_dur(stalled_for)} 既没有输出、也没有落盘、"
                        f"CPU 也不再涨（阈值 {stall_after}s），已终止。"
                        "⛔ 这条通道在空转：立刻交给降级链，别等阶段总超时")
            elif silenced_for is not None:
                head = (f"silence_timeout: 子进程 {_human_dur(silenced_for)} 没吐一个字"
                        f"（阈值 {kill_after}s），已终止。"
                        "⛔ 静默≠慢：先确认这一席是不是根本不干活")
            else:
                head = f"timeout: 超时 {timeout:.0f}s，已终止"
            if echo:
                try:
                    mark = "🔇" if silenced_for is not None else "⏱"
                    echo_stream.write(f"    │ {mark} {head}\n")
                    echo_stream.flush()
                except (BrokenPipeError, ValueError):
                    pass
            if directory is not None:
                try:
                    log(Path(directory), head)
                except Exception:  # noqa: BLE001
                    pass
            return {
                "ok": False,
                "exit": None if proc is None else proc.returncode,
                "timeout": True,
                "silence_timeout": silenced_for is not None,
                "silenced_seconds": round(silenced_for or 0, 1),
                "stall_timeout": stalled_for is not None,
                "stalled_seconds": round(stalled_for or 0, 1),
                "output_lines": output_lines,
                "output": head + "\n" + finish_output("".join(buf), keep)[0],
                "dropped_head_chars": dropped_head[0],
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }
        state_ref["done"] = True
        reader.join(timeout=5)
        return {
            "ok": proc.returncode == 0,
            "exit": proc.returncode,
            "output_lines": output_lines,
            "output": finish_output("".join(buf), keep)[0],
            "dropped_head_chars": dropped_head[0],
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "exit": None,
            "output": f"run_command 起不来：{exc}",
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }


def scan_violations(changes, task, base=None):
    """按白名单与保护路径扫改动面（纯函数，便于每轮重算，⛔ 不缓存中途快照）。

    2026-11-27 修（航次 61127LC 实测）：`changed_paths` 用 `git ls-files --others`
    会把**引擎自己写的过程件**（`loop.jsonl`／`loop.log`／`evidence/` 下的回执）也算成「改动」，
    于是 `scan_violations` 判它们 `outside_allowlist` ⇒ 整卡停在 `blocked=violations`。
    实测：`test=0 review=pass goal=pass` 全过，却因为两条日志被判越界而搁浅。

    判据：`allowed_paths` 是**业务路径白名单**，管的是「实现器动了哪些业务文件」；
    引擎自己的运行记录不是实现器的改动，⛔ 不该进这个判据。

    2026-11-28 修（航次 61127MA 实测，17 条误判）：`changed_paths` 返回的是**相对路径**
    （`skills/animal-print/.gitignore`），而 `allowed_paths` 是**绝对路径**
    （`~/<库>/skills/animal-print/`）⇒ `is_within` 前缀比不中 ⇒
    **白名单内的文件全被判越界**，整卡停在 `blocked=violations`。

    ⚠️ 拼路径要用**主仓**，⛔ 不是 worktree：worktree 在 `.aurora/worktrees/<id>/` 下，
    拼出来是 `<worktree>/skills/...`，与白名单的 `<主仓>/skills/...` 永远不相等
    （第一版就是拼 worktree，实测 5 条全误判）。
    """
    violations = []
    for path in changes:
        category = runtime_policy.classify_path(
            path, allowed_paths=task["allowed_paths"],
            protected_paths=task["protected_paths"], repo_base=base)["category"]
        if category in {"tool_runtime", "engine_artifact"}:
            continue
        # 相对路径 → 绝对（拼主仓），再比白名单
        probe = path
        if base is not None and not os.path.isabs(probe):
            probe = os.path.normpath(str(Path(base) / probe))
        # ⚠️ 白名单本身可能是**相对**的（自检夹具就写 `src/`），而 probe 是绝对路径。
        # 判据：两种形态都试一次——绝对 probe 比绝对白名单，相对 path 比相对白名单。
        _allow = task["allowed_paths"]
        _prot = task["protected_paths"]
        if not (is_within(probe, _allow) or is_within(path, _allow)):
            violations.append({"type": "outside_allowlist", "path": path})
        if is_within(probe, _prot) or is_within(path, _prot):
            violations.append({"type": "protected_path", "path": path})
    return violations



def recover_verified_checkpoint(directory, task, worktree_path):
    """外层杀掉引擎后，只从带指纹的阶段账恢复可复用实现。"""
    receipt_path = Path(directory) / "evidence" / "receipt.json"
    if receipt_path.is_file() or not worktree_path or not Path(worktree_path).is_dir():
        return None
    ledger_path = Path(directory) / "evidence" / "ledger.jsonl"
    try:
        rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    current_fp = worktree_fingerprint(Path(worktree_path))
    repo = Path(directory).parents[2]
    build_command = task.get("build_command")
    test_command = task.get("test_command")
    expected_build = {build_command, _rebase_to_worktree(build_command, str(repo), str(worktree_path))}
    expected_test = {test_command, _rebase_to_worktree(test_command, str(repo), str(worktree_path))}
    implementations = [(i, row) for i, row in enumerate(rows)
                       if row.get("stage") in {"implement", "fix"}
                       and row.get("source") == "live" and row.get("exit") == 0
                       and not row.get("timeout")]
    if not implementations:
        return None
    impl_index, impl = implementations[-1]
    expected_impl = task.get("implement_command") if impl.get("stage") == "implement" else task.get("fix_command")
    if impl.get("command") != expected_impl:
        return None
    builds = [(i, row) for i, row in enumerate(rows) if i > impl_index
              and row.get("stage") == "build" and row.get("command") in expected_build
              and row.get("source") == "live" and row.get("exit") == 0 and not row.get("timeout")]
    tests = [(i, row) for i, row in enumerate(rows) if i > impl_index
             and row.get("stage") == "test" and row.get("command") in expected_test
             and row.get("source") == "live" and row.get("exit") == 0 and not row.get("timeout")]
    if not builds or not tests:
        return None
    build_index, build = builds[-1]
    test_index, test = tests[-1]
    if build_index >= test_index:
        return None
    for row in (build, test):
        if (row.get("tested_fingerprint_drift") is not False
                or row.get("tested_fingerprint_before") != current_fp
                or row.get("tested_fingerprint_after") != current_fp):
            return None
    episode = 1
    try:
        episode = int(read_json(Path(directory) / "ledger.json").get("episode") or 1)
    except (OSError, ValueError, AttributeError):
        pass
    task_record = read_json(Path(directory) / "task.json")
    current_run = task_record.get("current_run") or {}
    launch_path = Path(directory) / "evidence" / "launch.json"
    launch_record = read_json(launch_path) if launch_path.is_file() else {}
    prior_launch_id = (current_run.get("launch_id") or launch_record.get("launch_id")
                       or "legacy-unbound")
    resume_plan = runtime_policy.build_resume_plan(
        task["id"], episode, prior_launch_id, current_fp,
        {"source": "recovered_checkpoint", "skipped": True,
         "stage": impl.get("stage"), "command": impl.get("command"), "at": impl.get("at")},
        build, test,
        ["engine_interrupted"],
        ["evidence/ledger.jsonl", "evidence/resume_plan.json"],
        launch_id=os.environ.get("AURORA_LAUNCH_ID") or None,
        attempt_id=os.environ.get("AURORA_ATTEMPT_ID") or None,
        run_id=current_run.get("run_id"),
        started_at=current_run.get("started_at"),
        policy_version=current_run.get("policy_version") or runtime_policy.POLICY_VERSION,
    )
    write_json(Path(directory) / "evidence" / "resume_plan.json", resume_plan)
    return resume_plan


def load_resume_receipt(directory, task, worktree_path):
    path = Path(directory) / "evidence" / "receipt.json"
    if path.is_file():
        try:
            return read_json(path)
        except (OSError, ValueError):
            return None
    return recover_verified_checkpoint(directory, task, Path(worktree_path or ""))



def can_skip_implement(prior_receipt, worktree_path, host_mode=False):
    """续跑时能不能跳过实现器（2026-11-24 加）。

    **为什么只跳实现器，不跳 build/test**：实现器是模型调用，一次几毛到几块；build/test 是
    shell 命令，几秒。所以「重跑 build/test 确认 worktree 还是好的」几乎免费，而「重跑实现器」
    是真花钱。同类的 Temporal／Dagster 也是这个思路：从失败的节点续跑，不重跑已完成的。

    四个条件全满足才跳，⛔ 少一条就老实重跑实现器：
      1. 上一轮确实跑过实现器，且它成功了（`step == 0`）——否则代码可能是半成品。
      2. 上一轮 build 和 test 都过了（`build == 0 and test == 0`）——证明这份代码是好的。
      3. 上一轮卡在评审或目标，不是卡在测试——测试红说明代码有问题，得让实现器修。
      4. worktree 指纹与上一轮一致——人可能手工改过文件，改过就不认旧结论。

    返回 (能不能跳, 一句话原因)。原因要进日志，⛔ 不能悄悄跳。
    """
    if not prior_receipt:
        return False, "没有上一轮回执，无从对账"
    if prior_receipt.get("kind") == "resume_plan":
        required = {"build", "test", "goal", "review", "host_signature"}
        if not required.issubset(set(prior_receipt.get("must_rerun") or [])):
            return False, "恢复计划没有完整保留必跑闸门"
        if not worktree_path.exists():
            return False, "worktree 不在了"
        if worktree_fingerprint(worktree_path) != prior_receipt.get("fingerprint"):
            return False, "worktree 内容与恢复计划指纹不一致"
        if not (prior_receipt.get("prior_build") or {}).get("ok") or not (prior_receipt.get("prior_test") or {}).get("ok"):
            return False, "恢复计划里的历史 build/test 未通过"
        return True, "按 resume_plan 复用已验证实现；build/test/goal/review/host_signature 全部重跑"
    if not worktree_path.exists():
        return False, "worktree 不在了"
    _handoff = worktree_path.parent.parent / "tasks" / worktree_path.name / "evidence" / "implement.done.json"
    _delivered = False
    if _handoff.exists():
        _h, _handoff_error, _ = validate_host_handoff(_handoff, worktree_path, prior_receipt)
        if _handoff_error and host_mode:
            return False, "宿主交接单无效：" + _handoff_error
        _delivered = _h is not None and _handoff_error is None
    attempts = prior_receipt.get("attempts") or []
    if not attempts:
        return False, "上一轮没有 attempt 记录"
    last = attempts[-1]
    if last.get("step") != 0:
        # 2026-11-28 补：退出码非 0 ≠ 活没干完。实测浮龟卡：上游周额度耗尽，
        # 实现器每轮都退 1，但 4 个文件已完整落盘、build/test/goal 全过、指纹稳定。
        # 判据：有 `implement.done.json` 交接单 ＋ 下游闸全绿 ＋ 指纹与回执一致 ⇒ 活已交付，
        # 可以跳实现器直接走闸门。⛔ 三样缺一就不跳（⛔ 不拿「看起来差不多」当交付）。
        _gates_ok = (last.get("build") == 0 and last.get("test") == 0
                     and last.get("goal") in {"pass", "not_declared", "ignored_no_check"})
        if not (_delivered and _gates_ok):
            return False, f"上一轮实现器没成功（step={last.get('step')}），代码可能是半成品"
        # 继续往下走指纹对账；对上了才真跳。
    if last.get("build") != 0 or last.get("test") != 0:
        return False, (f"上一轮 build/test 没过（build={last.get('build')} "
                       f"test={last.get('test')}），得让实现器修")
    if last.get("review") == "pass" and last.get("goal") in {"pass", "not_declared", "ignored_no_check"}:
        return False, "上一轮其实是全绿的，没有可跳的东西"
    # 2026-12-01 订正（61128VA 实测）：评审已经判**实质 fail 并放行修复**，实现器却因为
    # 「build/test 绿＋指纹未变」被判可以跳 ⇒ 修复轮一次没跑，同一份证据重评还是 fail，
    # 最后一轮预算就这么烧掉了（STOP attempts_exhausted，日志里 skip implement 与
    # repair_allowed=True 同时出现）。判据：**有待修的实质 fail 就不是「可跳」**——
    # build/test 绿只证明旧交付没坏，不证明评审指出的缺口被补上了。
    if prior_receipt.get("repair_allowed") and (
            (prior_receipt.get("review_failure") or {}).get("kind") == "substantive_fail"
            or "fail" in str(prior_receipt.get("review_stop_reason") or "")
            or str(prior_receipt.get("review_block") or "") in {"reviews_vote", "substantive_fail"}):
        # 但**只有卡上真给了 fix_command 才拦**：没给修令的卡，实现器无从修，
        # 那种 fail 只能靠人改证据／环境（自检里的 skipme 就是这类：评审看一个标记文件，
        # 人 touch 一下就该过），拦住它等于逼着一轮不会改变任何东西的实现器白跑。
        _task_json = (worktree_path.parent.parent / "tasks" / worktree_path.name
                      / "task.json")
        try:
            _decl = json.loads(_task_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _decl = {}
        if str(_decl.get("fix_command") or "").strip():
            return False, ("上一轮评审判实质 fail 且已放行修复（repair_allowed=True），"
                           "卡上有 fix_command 但实现器还没跑过修复 ⇒ 必须真修，⛔ 不跳")
    reviewed = prior_receipt.get("fingerprint")
    if not reviewed:
        return False, "上一轮回执没记指纹（旧版本留下的），无法确认 worktree 没被动过"
    if worktree_fingerprint(worktree_path) != reviewed:
        return False, "worktree 内容与上一轮不一致（可能被人改过），不认旧结论"
    _step_note = ("step=0" if last.get("step") == 0
                  else f"step={last.get('step')} 但交接单在、闸全绿")
    return True, (f"上一轮实现/build/test 都过了（{_step_note} build={last.get('build')} "
                  f"test={last.get('test')}），只卡在 review={last.get('review')}／"
                  f"goal={last.get('goal')}；worktree 指纹未变，跳过实现器省钱")


def standard_fingerprint(task):
    """整张卡的「标准」指纹：验收 ＋ 路径边界 ＋ 命令 ＋ 席次 ＋ 实现席 ＋ **引擎版本**。

    为什么要第二个指纹：acceptance_fingerprint 只答「判什么算过」。
    2026-11-26 实测另一种事故——`allowed_paths` 写窄了，实现被拦成越界、attempts 用尽；
    人把路径补上再 resume，指纹没变（验收没变）⇒ 预算不换段、仍判「已达上限」，卡死。
    标准变了就该重开一段预算；⛔ 但**不许**顺手丢掉 worktree——路径放宽不是「旧代码作废」。

    2026-11-27 补 `engine`（航次 61127LC 实测）：上面那条只管「卡变了」，
    漏了「**引擎变了**」。现场——卡因为 `scan_violations` 把引擎自己的 `loop.jsonl`
    判成越界而 stuck；宿主修了 `scan_violations`，再 `--resume`，**指纹没变**
    （卡上一个字都没改）⇒ 预算不换段 ⇒ 仍判「已达上限 2/2」⇒ 卡死。
    修好的判据根本没机会跑。

    判据：**引擎的裁决逻辑变了，等价于标准变了**——同一张卡在新旧引擎下会得出不同结论。
    所以把引擎自身（`aurora.py` 的 size+mtime）纳入指纹：
    改了代码 ⇒ 指纹变 ⇒ 预算换段 ⇒ 新判据能跑上。⛔ 不靠人记得升 VERSION。
    """
    payload = {
        "acceptance": task.get("acceptance"),
        "goal": task.get("goal"),
        "goal_check": task.get("goal_check"),
        "allowed_paths": task.get("allowed_paths"),
        "protected_paths": task.get("protected_paths"),
        "build_command": task.get("build_command"),
        "test_command": task.get("test_command"),
        "test_groups": task.get("test_groups"),
        "review_commands": task.get("review_commands"),
        "implementer": task.get("implementer"),
        "max_attempts": task.get("max_attempts"),
        "engine": _engine_stamp(),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _engine_stamp():
    """引擎自身的指纹：版本号 + 本脚本的 size/mtime。

    ⛔ 不只用 VERSION：改代码不一定记得升版本号，而「忘了升」正好是最常见的形态。
    ⛔ 不用整份源码 hash：那是每次读盘 400KB，且注释改动也会换段（太吵）。
    size+mtime 足够区分「这份代码动过没有」，且零成本。
    """
    try:
        st = os.stat(__file__)
        return f"{VERSION}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        return f"{VERSION}:unknown"


REVIEW_VERDICTS = {"pass", "fail", "abstain", "split"}
NON_SUBSTANTIVE_REVIEW_STATES = {
    "abstain", "split", "unknown", "invalid", "reviewer_unavailable",
    "waiting_host_signature",
}


def parse_review_verdict(output, reviewer_id=None, legacy_exit=None):
    """按统一评审契约解析票面，并保留旧调用方的 reason 词表。"""
    normalized = review_policy.normalize_vote(
        {"output": output, "exit": legacy_exit, "reviewer_id": reviewer_id},
        expected_reviewer_id=reviewer_id,
    )
    verdict = normalized["verdict"]
    if verdict == "waiting_host_signature":
        return verdict, "waiting_host_signature"
    if verdict == "reviewer_unavailable":
        return verdict, "reviewer_unavailable"
    contract = normalized["contract"]
    if verdict in {"pass", "fail", "abstain", "split"}:
        return verdict, "json" if normalized.get("parsed_vote") is not None else "legacy_text"
    aliases = {"invalid_enum": "invalid_verdict_enum"}
    reason = aliases.get(contract, contract)
    if legacy_exit not in (None, 0) and reason == "no_verdict":
        reason = "command_failed_no_verdict"
    return verdict, reason


def review_verdict(result):
    """取评审票面；无票、坏票、弃权与分歧都不是通过票。"""
    result = result or {}
    verdict, _ = parse_review_verdict(result.get("output"), legacy_exit=result.get("exit"))
    if verdict in {"pass", "fail"}:
        for line in reversed((result.get("output") or "").splitlines()):
            if not line.strip().startswith("{"):
                continue
            try:
                response = json.loads(line)
            except json.JSONDecodeError:
                break
            if isinstance(response, dict) and response.get("status") in {
                    "waiting_host_signature", "invalid_host_signature",
                    "reviewer_unavailable", "review_invalid"}:
                return response["status"]
            break
    return verdict


def review_stop_reason(votes):
    """只有实质 fail 可以进实现器修复；其余非通过态必须停下补证据／换席。"""
    if "fail" in votes:
        return "reviews_vote"
    for state in ("waiting_host_signature", "reviewer_unavailable", "invalid", "abstain", "split", "unknown"):
        if state in votes:
            return state
    return "reviews_vote"


def review_vote_stop_reason(votes):
    if any(vote.get("valid") and vote.get("verdict") == "fail" for vote in votes):
        return "reviews_vote"
    for state in ("waiting_host_signature", "reviewer_unavailable", "invalid",
                  "abstain", "split", "unknown"):
        if any(vote.get("status") == state or vote.get("reason") == state
               or vote.get("verdict") == state for vote in votes):
            return state
    return review_stop_reason([vote.get("verdict", "unknown") for vote in votes])


def acceptance_fingerprint(task):
    """卡上「判什么算过」的指纹：acceptance／goal／goal_check 三者。

    resume 时拿它比对，就能回答「人是不是改了验收标准」——
    以前无条件复用旧 worktree，改了标准再 resume 等于拿旧代码验新标准（已知缺口 #4）。
    """
    payload = {
        "acceptance": task.get("acceptance"),
        "goal": task.get("goal"),
        "goal_check": task.get("goal_check"),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def compute_gaps(task, no_review):
    """没验的（1.30.6）：只列「卡上自己声明的」与「引擎当场能证的」两类。⛔ 一条都不猜。

    不带成本那条：多数卡不上报用量，每张卡都报一次会把这一栏吵成没人读的噪音；
    成本读数的边界仍由 meter 与执行规则承担。
    """
    gaps = [{"what": str(item).strip(), "source": "card"} for item in (task.get("known_gaps") or [])]
    # 反向用例（falsifier，2026-11-29）：写卡人声明的「什么情况这张卡应判失败」。
    # 借 gaps 栏显示（同为卡上自述），标签区分开——它不是「没验」，是「判负条件」。
    # ⛔ 不参与放行，只让写卡时的假设显性化、事后可对账。
    for item in (task.get("falsifier") or []):
        gaps.append({"what": "判负条件：" + str(item).strip(), "source": "falsifier"})
    if (task.get("goal") or "").strip() and not (task.get("goal_check") or "").strip():
        gaps.append({"what": "目标未验：卡写了 goal 却没给 goal_check，「目标达成没有」无人核",
                     "source": "engine"})
    if no_review:
        gaps.append({"what": "独立票缺失：approval_policy=none，评审与验收票按声明豁免",
                     "source": "engine"})
    return gaps


def gaps_section(gaps):
    """缺口栏的正文行。放行路径与停卡路径共用一份，⛔ 不各写一段（两处各写一份必漂）。"""
    lines = ["", "## 没验的（gaps）"]
    if gaps:
        for item in gaps:
            if item["source"] == "card":
                tag = "卡上声明"
            elif item["source"] == "falsifier":
                tag = "卡上判负条件"
            else:
                tag = "引擎按现有判据认定"
            lines.append(f"- （{tag}）{item['what']}")
        lines.append("")
        lines.append("> 这栏不参与放行：上面该绿的仍要绿。它只说明这趟**验到哪为止**——"
                     "要更硬的结论，补 goal_check／补评审席／给实现器一个会回报用量的通道。")
    else:
        lines.append("- 无（三类证据到齐，且卡上没声明额外缺口）")
        lines.append("")
        lines.append("> 「无」是按现有判据算出来的：只证明这套闸门都过了，⛔ 不等于这段代码全对。")
    return lines


def evaluate_escalation(directory, task, worktree_path, attempts, tests_ok, review_results,
                        reviews_pass, goal_result, deadline=None):
    """分歧闸（L1）：只在三种**可计算**情况下升级，⛔ 不接受「模型觉得难」。

    抽成函数是为了让「次数用尽停卡」那条路径也能产出诊断——以前评审一挂就直接
    attempts_exhausted 返回，人连 escalation.json 都拿不到，等于夜里报废且不知为什么。
    评审席（panel_commands）有分歧检测权、**没有通过权**：只产出 settled/split，
    ⛔ 永远不写 state、不进 ready 合取。
    """
    triggers = []
    flips = [item["test"] for item in attempts if item.get("test") is not None]
    threshold = int(task.get("flip_threshold", 2))
    pass_at = [index for index, code in enumerate(flips) if code == 0]
    fail_at = [index for index, code in enumerate(flips) if code != 0]
    # 真 flaky = 同一份代码给出两种结果。有 fix_command 时「先失败后通过」是自愈，
    # 不算翻转；只有「通过之后又失败」才算。没有 fix_command 时同一条命令跑两次结果不同即算。
    if len(flips) >= threshold and pass_at and fail_at:
        if max(fail_at) > min(pass_at) or not task.get("fix_command"):
            triggers.append("flaky_evidence")
    if tests_ok and review_results and not reviews_pass:
        triggers.append("review_contradicts_tests")
    if goal_result is not None and bool(goal_result["ok"]) != tests_ok:
        triggers.append("goal_contradicts_tests")

    escalation = {"triggers": triggers, "panel": [], "verdict": "not_triggered", "note": ""}
    if not triggers:
        return escalation
    panel_commands = task.get("panel_commands") or []
    if not panel_commands:
        escalation["verdict"] = "no_panel"
        escalation["note"] = "触发了分歧闸但卡上没给 panel_commands；保持原判，等人定夺"
    else:
        # 串行＋盲评：一次只开一席，出现互斥或两席一致就停。
        # 盲＝后席只拿到 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它
        # （锚定会把「席位数＝独立意见来源」做成假的）。
        seats = []
        budget = int(task.get("panel_budget") or 0)
        started = time.monotonic()  # ⛔ 别用 time.time()：和 monotonic 相减会得出巨大的负数剩余时间，预算永远用不完
        stop_reason = "seats_exhausted"
        for index, command in enumerate(panel_commands, start=1):
            elapsed = time.monotonic() - started
            remaining = float(task["timeout_seconds"])
            if budget:
                remaining = min(remaining, budget - elapsed)
            if deadline is not None:
                remaining = min(remaining, deadline - time.monotonic())
            if remaining <= 0:
                stop_reason = "budget_exhausted"
                break
            env = stage_env(task, "panel", directory)
            env["AURORA_PANEL_SEAT"] = str(index)
            seat = run_command(command, worktree_path, remaining, env=env, label="panel",
                               heartbeat_directory=directory)
            ledger_append(directory, {
                "at": utc_now(), "stage": "panel", "seat": index, "command": command,
                "exit": seat.get("exit"), "ok": bool(seat.get("ok")),
                "elapsed_seconds": seat.get("elapsed_seconds"),
                "source": "live", "counts_toward_ready": False,
            })
            verdict, parse_reason = parse_review_verdict(seat["output"])
            seats.append({"seat": index, "command": command, "exit": seat["exit"],
                          "verdict": verdict, "parse_reason": parse_reason,
                          "output": seat["output"]})
            # split 是实质分歧诊断，必须立即停；abstain/unknown/invalid 等才不算票。
            known = [item["verdict"] for item in seats
                     if item["verdict"] in {"pass", "fail", "split"}]
            if "split" in known:
                stop_reason = "split_found"
                break
            if len(set(known)) > 1:
                stop_reason = "disagreement"
                break
            if len(known) >= 2:
                stop_reason = "agreement"
                break
        escalation["panel"] = seats
        escalation["panel_budget"] = budget or None
        escalation["panel_elapsed"] = round(time.monotonic() - started, 3)
        escalation["panel_stop"] = stop_reason
        known = [item["verdict"] for item in seats
                 if item["verdict"] in {"pass", "fail", "split"}]
        if "split" in known or len(set(known)) > 1:
            escalation["verdict"] = "split"
        elif len(known) >= 2 and len(set(known)) == 1:
            escalation["verdict"] = known[0]
        else:
            # 单席（或唯一一席 unknown）不足以构成「合议」，也不足以定分歧
            escalation["verdict"] = "panel_incomplete"
        escalation["note"] = ("评审席只作分歧检测，⛔ 不改 state；"
                              + ("split ⇒ 该开双路（L2 未实现），请人工定夺" if escalation["verdict"] == "split"
                                 else "席数/预算不足，结果不完整；保持原判，请人工定夺"))
    write_json(directory / "evidence" / "escalation.json", escalation)
    log(directory, "escalation triggers=" + ",".join(triggers) + " verdict=" + escalation["verdict"])
    return escalation


def run_task(repo, task_id, cost=None, resume=False, rework=False, as_json=False):
    # 按阶段续跑（2026-11-24 加）：默认 False＝老实重跑实现器。只有 resume 分支会置 True。
    skip_implement = False
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        task = card_from_disk(repo, task_id)  # 索引缺这张卡 ⇒ 按盘上补，⛔ 不谎报「没这张卡」
        if task is not None:
            log(task_dir(repo, task_id), "card resolved from disk (index lacks it)")
    else:
        # 2026-11-28 修（§2.421 同族）：索引是**声明入口**，但推进类字段（max_attempts、
        # worktree、branch）盘上才是真源。旧版只读索引，于是人把 max_attempts 改到 4，
        # 引擎仍按索引里的 2 判「已达上限」——卡死且看不出原因。
        _disk = card_from_disk(repo, task_id)
        if isinstance(_disk, dict):
            task = dict(task)
            for _key in ("max_attempts", "worktree", "branch", "worktree_mode",
                         "worktree_sparse_scope", "vessel", "implement_command",
                         "fix_command", "sailor_model"):
                if _disk.get(_key) is not None:
                    task[_key] = _disk[_key]
    if task is None:
        # 打错 id 是最常见的新手坑；⛔ 别只说「找不到」，把可选的列出来。
        available = [item["id"] for item in tasks]
        raise AuroraError(
            f"task not found: {task_id!r}",
            fix=(f"卡集里现有这些 id：{', '.join(available)}"
                 if available else "卡集是空的，先 `init --file <你的卡集.json>` 写卡"),
        )
    if task.get("_card_error"):
        raise AuroraError(
            f"航卡 {task_id!r} 定义无效：{task['_card_error']}",
            fix="只修这张卡的字段；其它卡不受影响。修完后重新 run，⛔ 不必重建整库")
    directory = task_dir(repo, task_id)
    directory.mkdir(parents=True, exist_ok=True)
    directory.joinpath("evidence").mkdir(parents=True, exist_ok=True)
    if not as_json:
        section("发船", "run")

    # 用户规则读不到就停（2026-11-25 加，E 批）：卡内副本坏了不等于「按默认跑」。
    rule_warnings = verify_rules_readable(repo, task, directory)
    # 前置预检（甲批）：确定性缺项在花钱前就拒，⛔ 不建 worktree、⛔ 不跑实现器。
    blocking, warnings = preflight_refusals(task_with_default_roles(task, repo), repo=repo)
    warnings.extend(rule_warnings)
    for item in warnings:
        log(directory, f"preflight warn {item['code']}: {item['detail']}")

    # 静默看门狗先说清判据（2026-11-27 晚加）：不然「10 分钟没动静就被掐」是暗规则。
    _kill = _silence_kill(task.get("implement_command"))
    if _kill > 0:
        log(directory, "静默看门狗：实现器按通道类型给窗口（快照型 JSON 默认不按静默判死，"
                       "只受阶段总超时约束；其它 %s）；当前 %s（心跳每 %ss，"
                       "AURORA_SNAPSHOT_SILENCE_KILL／AURORA_SILENCE_KILL 可调）"
            % (_human_dur(SILENCE_KILL), _human_dur(_kill), _silence_tick()))
    # 来源与投递欠账（E 批）：只报，⛔ 不自动重试、⛔ 不改游标、⛔ 不进裁决。
    for name, entry in sorted(resolve_sources(task, directory).items()):
        if entry.get("last_fail"):
            log(directory, f"source unreadable {name}: {entry['last_fail']}")
            print(f"⚠️ 来源 {name} 上次读不到（{entry['last_fail']}）——游标停在 "
                  f"{entry.get('cursor') or '未设'}，⛔ 别当成「没有新内容」", file=sys.stderr)
    pending_delivery = pending_deliveries(directory)
    if pending_delivery:
        keys = ", ".join(str(item.get("key")) for item in pending_delivery)
        log(directory, "delivery pending: " + keys)
        print(f"⚠️ 有 {len(pending_delivery)} 项投递结果不明（maybe posted）：{keys}"
              f"——先核历史再决定重发", file=sys.stderr)

    # 同组活卡（2026-11-24 加，A2）：`resource_group` 的串行只在**同一个并行器进程内**有效，
    # 两个并行器同开、或人手动 run 时彼此看不见。这里在花钱前探一次 `.lock`，
    # 把「这组已经有人在跑」说出来。⛔ 只警告不拒——两卡可能只是共享一个本地库、并不是同一份资源。
    group = task.get("resource_group")
    if group:
        for peer in group_peers(repo, task, probe_lock=True):
            if peer["live"]:
                log(directory, f"peer live {peer['id']}: {peer['state']}")
                print(f"⚠️ resource_group={group} 的 {peer['id']} 正在 {peer['state']}"
                      f"（跨进程在跑）——同组不并发，先确认它抢的资源与这张不重叠",
                      file=sys.stderr)
    # ── 船员闸（2026-11-25 加，F 批）──────────────────────────────────
    # 事故：`setup.py --yes` 静默跳过角色问话 ⇒ 卡上 approval_policy=none ⇒ 没有船长。
    # 为了跑绿，operator 自己编了 `python3 -c "print(pass)"` 当评审席——恒 0 的船长，
    # 整道闸变装饰（references/首航问话.md 第 28 行明令禁止）。
    # 这里在花钱前拦：没选角、或角色命令已不可用，就不许发船。
    # 卡级 crew 段盖在全局之上（1.30.9）：一次航次一套船员，⛔ 不污染全局默认。
    crew_state, crew_overridden, crew_is_card = crew.merge_card_crew(crew.load(repo), task)
    # 角色字段默认留空：运行时在内存中继承全局，⛔ 不把默认值写回卡面。
    task = task_with_default_roles(task, repo)
    if crew_overridden:
        log(directory, "船员：卡上覆盖了 " + "、".join(crew_overridden) + "（全局那份不动）")
    # 探活结果带缓存：配置没变且十几分钟内探过就复用，不必每次发船都真跑四个模型
    # （2026-11-25 实测换船员后每次 run 开头花 76 秒探活，屏幕全是心跳）。
    #
    # 2026-11-28（61128SA）：探活集合按**本轮实际执行者**裁剪。
    # implementer=host 已有交接单时，水手不会执行；旧实现可复用时同理。
    # 旧版仍深探 sailor＋fallback，白等数分钟还耗额度，甚至让宿主交接被水手故障挡住。
    # ⛔ 不是关掉评审闸：实际会跑的评审席仍走原探活与 fallback。
    _skip_sailor_probe = False
    _skip_sailor_reason = None
    _host_handoff_error = None
    if task.get("implementer") == "host":
        _marker = directory / "evidence" / "implement.done.json"
        if _marker.is_file():
            _prior_receipt_path = directory / "evidence" / "receipt.json"
            try:
                _prior_receipt = read_json(_prior_receipt_path) if _prior_receipt_path.exists() else None
            except (OSError, ValueError):
                _prior_receipt = None
            _handoff, _handoff_error, _fingerprint_verified = validate_host_handoff(
                _marker, task.get("worktree"), _prior_receipt)
            if _handoff_error:
                _host_handoff_error = _handoff_error
                log(directory, "STOP host 交接单校验失败：" + _handoff_error,
                    event="host_handoff_invalid", blocked_reason="host_handoff_invalid")
            else:
                _skip_sailor_probe = True
                _skip_sailor_reason = ("implementer=host 且交接单已通过 schema"
                                       + ("／工作树指纹校验" if _fingerprint_verified
                                          else "；旧交接未声明指纹，后续 build/test 会重新钉指纹"))
    if not _skip_sailor_probe and resume and not rework:
        _old_worktree = directory / "task.json"
        try:
            _old_record = read_json(_old_worktree) if _old_worktree.exists() else {}
        except (OSError, ValueError):
            _old_record = {}
        _prior_receipt = load_resume_receipt(directory, task, _old_record.get("worktree"))
        _can_skip, _why = can_skip_implement(
            _prior_receipt, Path(_old_record.get("worktree") or ""),
            host_mode=task.get("implementer") == "host")
        if _can_skip:
            _skip_sailor_probe = True
            _skip_sailor_reason = "本轮将复用旧实现并跳过水手：" + _why
    if _skip_sailor_probe:
        # 只复用**现成缓存**，没有就明确记未探；⛔ 调 probe_cached 把水手又跑一遍。
        # 水手本轮不执行，其旧失败也不能参与本轮 fallback／needs_reassign；
        # 否则「不探活」只省了等待，却仍被历史红卡住（61128SA 自检抓到）。
        _cache = (crew_state or {}).get("probe_cache") or {}
        _cached_roles = dict(_cache.get("roles") or {})
        _cached_roles.pop("sailor", None)
        _cached_roles["sailor"] = {
            "ok": None, "skipped": True, "reason": _skip_sailor_reason,
        }
        crew_probe = {"ok": False, "roles": _cached_roles, "deep": False,
                      "skipped_roles": ["sailor"], "sailor_skipped": True}
        probe_cached = False
        log(directory, "按本轮执行者探活：跳过 sailor —— " + _skip_sailor_reason,
            event="probe_scope", skipped=["sailor"], reason=_skip_sailor_reason)
    else:
        crew_probe, probe_cached = crew.probe_cached(crew_state, repo=repo)
    if probe_cached:
        log(directory, "船员探活复用缓存（%ds 内、配置未变），跳过真跑" % crew_probe.get("cache_age_s", 0))
    # 2026-11-28 加（用户令「全批」）：探活失败先试 fallback 链，⛔ 不直接停卡。
    # 今天实测三条通道坏两条（豆包 no_doubao_tab、relay OAuth 过期），而 crew.json
    # 每个角色只有一个 command ⇒ 一个通道坏 = 一张卡死。两张卡都这么死的，
    # 活其实早干完了。这里按 fallback 链换下一个，换成了就落日志（换席是事实）。
    # ⛔ 卡级豁免/自带评审要提前算好：no_channel 阻断只在「真空」情形才拦，
    # 不该用一个新闸废掉 approval_policy=none 这个既有开关（2026-11-25 事故同形——
    # 自检 D1/commit 臂的卡就是 approval_policy=none，被 no_channel 误杀后到不了 ready）。
    card_has_reviews = bool(task.get("review_commands"))
    card_waived = task.get("approval_policy") == "none"
    _before_fail = [r for r, v in (crew_probe.get("roles") or {}).items()
                    if v.get("ok") is False and not v.get("skipped")]
    for _role in _before_fail:
        _new = crew.resolve_fallback(crew_state, _role, crew_probe)
        if _new is not crew_state and (_new.get(_role) or {}).get("_fallback_used"):
            crew_state = _new
            _used = _new[_role]
            log(directory, "船员 fallback：%s 首选不可用（%s）⇒ 换第 %d 个备用通道"
                % (_role, _used.get("_fallback_reason") or "?", _used["_fallback_used"]))
            # 换席后重探这一席，让下游看到真实状态
            try:
                _reprobe = crew.probe_role(dict(_used, role=_role))
            except Exception as exc:  # noqa: BLE001
                _reprobe = {"ok": False, "reason": f"重探炸了：{type(exc).__name__}"}
            crew_probe.setdefault("roles", {})[_role] = _reprobe
        elif (_new.get(_role) or {}).get("_no_channel"):
            crew_state = _new
            log(directory, "船员 fallback：%s 首选与全部备用都不可用 ⇒ no_channel"
                % _role)
    # 软限制收口（2026-11-29 教师令）：fallback 换席可能造成船长=大副同模型——
    # 触发方只会是大副（无通过权），让它沿链再退一位避开同源；链尽仍同源就
    # 留痕不拦（软限制不升级成闸）。
    _pre_mate = crew_state.get("mate") or {}
    crew_state = crew.dedupe_same_model_after_fallback(crew_state)
    _post_mate = crew_state.get("mate") or {}
    if _post_mate.get("_diversity_advance"):
        log(directory, "评审多样性：大副 fallback 与船长同模型 ⇒ 沿链再退一位"
            "（跳过 %d 个候选）" % len(_post_mate.get("_diversity_skipped") or []))
        try:
            _reprobe = crew.probe_role(dict(_post_mate, role="mate"))
        except Exception as exc:  # noqa: BLE001
            _reprobe = {"ok": False, "reason": f"重探炸了：{type(exc).__name__}"}
        crew_probe.setdefault("roles", {})["mate"] = _reprobe
    elif _post_mate.get("_diversity_stuck_same_model"):
        log(directory, "评审多样性：大副与船长同模型且 fallback 链尽——保留同源"
            "（软限制不拦，分歧信号会稀释）")
    if not card_has_reviews and not card_waived and any(
            (crew_state.get(r) or {}).get("_no_channel") for r in _before_fail):
        blocking.append({
            "code": "no_channel",
            "detail": "实现/评审席的首选与全部 fallback 通道都探活失败（"
                      + "；".join(r for r in _before_fail
                                 if (crew_state.get(r) or {}).get("_no_channel")) + "）",
            "fix": "① 修首选通道（豆包开 js_toggle／打开那个 App 刷新 token）；"
                   "② 或给该席补 fallback 链（crew.json 里 `fallback: [{command, model}, …]`）；"
                   "③ 或临时 `aurora crew assign --sailor \"<可用命令>\"`",
        })
    need_reassign, crew_reasons = crew.needs_reassign(crew_state, crew_probe)
    if _skip_sailor_probe:
        # skipped 是「本轮没有这位执行者」，不是失败；从阻断原因里剔除，但日志已留账。
        crew_reasons = [r for r in crew_reasons if not r.startswith("sailor 不可用")]
        need_reassign = bool(crew_reasons)
    if need_reassign:
        # 三种情形要分开，⛔ 不能一刀切：
        #  (a) 卡上自带评审（review_commands 非空）⇒ 尊重卡，不拦。
        #  (b) 卡上显式写 approval_policy=none ⇒ 这是**卡级豁免**，设计上合法（回执记 review_waived）。
        #      船员闸不该否决它——否则等于用一个新闸废掉一个既有开关。
        #      但必须大声警告：这正是 2026-11-25 那次事故的形态（没船长 + 编假评审）。
        #  (c) 卡上既没评审也没豁免 ⇒ 真空，拦。
        if card_has_reviews:
            log(directory, "crew gate: 卡上自带评审，船员未配置不阻断")
        elif card_waived:
            warnings.append({
                "code": "crew_waived_no_captain",
                "detail": "卡上 approval_policy=none 且没有可用船长（" + "；".join(crew_reasons) + "）"
                          "⇒ 这张卡没有任何独立评审，回执会记 review_waived",
                "fix": "确认这是你要的：真不需要评审就留着；否则先 `aurora crew assign` 再改卡",
            })
            log(directory, "crew gate: 卡级豁免 approval_policy=none，无船长，记警告放行")
            print("⚠️ 这张卡 approval_policy=none 且没有可用船长——没有任何独立评审。"
                  "回执会记 review_waived，commit 仍需人工签字。", file=sys.stderr)
        else:
            blocking.append({
                "code": "crew_unassigned",
                "detail": "没有船长：船员未配置或角色命令不可用（" + "；".join(crew_reasons) + "）",
                "fix": "先选角：`aurora crew assign`（交互）或 `aurora crew assign --sailor \"<命令>\" "
                       "--captain \"<命令>\"`；⛔ 别用 approval_policy=none 绕过——那等于没有评审",
            })

    if blocking:
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "preflight_refused",
            "refusals": blocking,
            "warnings": warnings,
            "cost": None if cost is None else float(cost),
            "cost_source": "caller" if cost is not None else "unknown",
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
        (directory / "evidence" / "result.md").write_text(
            "# 未运行（前置预检拒）\n\n"
            + "\n".join(
                f"- `{item['code']}`：{item['detail']}\n  - fix：{item.get('fix', '（未给修法，按 refusals 字段自查）')}"
                for item in blocking)
            + "\n",
            encoding="utf-8",
        )
        save_task(repo, task, "stuck", evidence=receipt)
        log(directory, "STOP preflight refused: " + ",".join(item["code"] for item in blocking))
        if as_json:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return EXIT_PREFLIGHT

    # 单写者锁（2026-11-23 加）：同一 task 同时只允许一个 run。拿不到锁立即退出，
    # ⛔ 不改状态——并发下写 task.json 本身就是事故。
    try:
        lock_handle = filelock.open_locked(directory / ".lock", blocking=False)
    except filelock.LockBusy:
        print(f"run_locked: {task_id} 已被另一个 run 持有", file=sys.stderr)
        return EXIT_LOCKED

    # 2026-11-29 修自锁：--resume 的孤儿态归一化必须先于航道占位。
    # 旧顺序是「先占位，后把 testing→stuck」；占位看见这张卡自己的 testing 状态，
    # 就判「已有在航状态，⛔ 不重复占位」，永远走不到后面的 resume 分支。
    # 这里只改**本次续跑使用的状态视图**，不写盘；真正的状态迁移仍在原分支里留痕。
    _resume_state_view = dict(task)
    if resume or rework:
        _prior_for_lane = read_json(directory / "task.json") if (directory / "task.json").exists() else {}
        _prior_state_for_lane = _prior_for_lane.get("state", task.get("state", "pending"))
        # task 可能来自索引（state 还是 ready_to_commit），视图必须以盘上推进态为底。
        _resume_state_view["state"] = _prior_state_for_lane
        if _prior_state_for_lane in {"fixing", "implementing", "reviewing", "testing", "building"}:
            _resume_state_view["state"] = "stuck"
        elif _prior_state_for_lane == "ready_to_commit" and rework:
            _resume_state_view["state"] = "stuck"

    # 航道原子占位（2026-11-28）：同一把锁内看容量与既有占位，⛔ 两个发船器同时超卖。
    # 显式 --force-all 由并行器传 AURORA_FORCE_ALL=1；这是用户明确选择的例外，必须留警告。
    import aurora_capacity as _lane_capacity
    _lane_record = None
    # 轻巡狩（2026-11-29 教师令，dx）：开船前点一遍系统内存占用点并提醒。
    # ⛔ 只提醒不拦船——拦船是 reserve_lane 的活（内存不足它会自己拒）；
    #    这里管的是「swap 已经在爆、开船前值得先看看大户」这类体检信息。
    try:
        _hogs = _lane_capacity.memory_hogs(repo)
        _advice = _lane_capacity.memory_pressure_advice(_hogs)
        if _advice:
            log(directory, _advice, event="memory_pressure_notice")
            print(_advice, file=sys.stderr)
    except Exception:
        pass  # 体检失败 ⛔ 不挡发船
    if _skip_sailor_probe:
        log(directory, "收尾直通：复用已交付实现，本轮不跑实现器 ⇒ 不占排队航道；"
                       "build／test／review／goal 与签字闸照常执行",
            event="lane_skipped", reason=_skip_sailor_reason)
    elif os.environ.get("AURORA_FORCE_ALL") != "1":
        _lane_deadline = time.monotonic() + 20.0
        while True:
            try:
                _lane_record = _lane_capacity.reserve_lane(repo, _resume_state_view)
                log(directory, "航道占位：{} 条 · 内存估算 {} MB · 磁盘估算 {} MB{}".format(
                    _lane_record["lanes"], _lane_record["memory_mb"], _lane_record["disk_mb"],
                    " · 独航" if _lane_record["exclusive"] else ""), event="lane_reserved")
                break
            except _lane_capacity.LaneUnavailable as exc:
                # 并行器已按容量排好批，短窗口的状态竞争在这里等待；手动 run 同样等 20s。
                # ⛔ 不把「另一张卡正在收尾」立刻写成永久搁浅。
                if time.monotonic() >= _lane_deadline:
                    prior_path = directory / "evidence" / "receipt.json"
                    try:
                        prior_receipt = read_json(prior_path) if prior_path.exists() else None
                    except (json.JSONDecodeError, ValueError, OSError):
                        prior_receipt = None
                    receipt = lane_unavailable_receipt(
                        task_id, prior_receipt, exc.detail, exc.reasons)
                    write_receipt(prior_path, receipt)
                    save_task(repo, task, "stuck", evidence=receipt)
                    log(directory, "STOP lane_unavailable: " + exc.detail)
                    filelock.release(lock_handle)
                    if as_json:
                        print(json.dumps(receipt, ensure_ascii=False, indent=2))
                    return EXIT_PREFLIGHT
                time.sleep(0.1)
    else:
        log(directory, "⚠️ AURORA_FORCE_ALL=1：用户显式强制全发，本次不做航道容量占位")

    try:
        cost_so_far = None if cost is None else float(cost)
        # 预算账本（D2）：这张卡的「已用尝试次数／累计花费」记在磁盘上，⛔ 不随进程结束消失。
        # ⛔ 与 `evidence/ledger.jsonl` 分开：那份记每条命令的事实，这份记预算。
        ledger = read_ledger(directory)
        ledger["task_id"] = task_id
        if _host_handoff_error:
            prior_path = directory / "evidence" / "receipt.json"
            try:
                receipt = dict(read_json(prior_path) or {})
            except (json.JSONDecodeError, ValueError, OSError):
                receipt = {}
            previous_reason = receipt.get("reason")
            if previous_reason and previous_reason != "host_handoff_invalid":
                receipt["previous_reason"] = previous_reason
            receipt.update({
                "task_id": task_id,
                "state": "stuck",
                "reason": "host_handoff_invalid",
                "blocked_reason": "host_handoff_invalid",
                "detail": _host_handoff_error,
                "worktree": task.get("worktree"),
                "branch": task.get("branch"),
                "updated_at": utc_now(),
            })
            write_receipt(prior_path, receipt, "host_handoff_invalid")
            ledger["skipped_reason"] = "host_handoff_invalid"
            write_ledger(directory, ledger)
            save_task(repo, task, "stuck", evidence=receipt,
                      worktree=task.get("worktree"), branch=task.get("branch"))
            (directory / "evidence" / "result.md").write_text(
                "# 宿主交接单无效\n\n- " + _host_handoff_error
                + "\n- 修正 `evidence/implement.done.json` 后再 `run --resume`。\n",
                encoding="utf-8")
            if as_json:
                print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return 3
        if cost_so_far is not None:
            # --cost 是「这次运行之前已经花掉的绝对数」⇒ 取历史最大值，⛔ 不累加（免得续跑重复计）。
            ledger["cost_declared"] = max(float(ledger.get("cost_declared") or 0.0), cost_so_far)
        max_attempts = int(task.get("max_attempts", 1))
        cost_ceiling = float(task["cost_ceiling"])
        if cost_so_far is not None and cost_so_far > cost_ceiling:
            receipt = {
                "task_id": task_id,
                "state": "stuck",
                "reason": "cost_ceiling",
                "blocked_reason": "cost_ceiling",
                "cost": cost_so_far,
                "cost_source": "caller",
                "cost_ceiling": cost_ceiling,
                "updated_at": utc_now(),
            }
            write_receipt(directory / "evidence" / "receipt.json", receipt)
            ledger["skipped_reason"] = "cost_ceiling"
            write_ledger(directory, ledger)
            save_task(repo, task, "stuck", evidence=receipt)
            log(directory, "STOP cost_ceiling exceeded")
            return REASON_EXIT["cost_ceiling"]

        worktree_record = directory / "task.json"
        old_record = read_json(worktree_record) if worktree_record.exists() else {}

        def apply_budget(reason, gate_only=False):
            """换段（有人明确换标准／明确重来）＋查尝试预算（D2）。

            返回 True＝可以继续跑；False＝预算用尽（回执与账本已写好，调用方直接返回即可）。
            ⛔ 裸 resume 不换段：它不是重置按钮。以前每次 resume 都把 attempts 归零，
            等于 max_attempts 只管第一次那一轮，续跑可以无限重来。
            gate_only 只放行复用已验实现、仅补评审闸门的续跑；循环仍受原上限约束，
            不会因此启动新的实现或修复。
            """
            nonlocal ledger
            if reason:
                ledger = start_episode(ledger, reason, standard_fp=standard_fingerprint(task))
                write_ledger(directory, ledger)
                log(directory, f"attempt budget 新起一段（{reason}）：本段尝试次数从头算，⛔ 历史一条都没删",
                    event="episode", episode=ledger["episode"], reason=reason)
            used = len(episode_attempts(ledger, ledger["episode"]))
            if used < max_attempts or gate_only:
                if gate_only and used >= max_attempts:
                    log(directory, "budget gate-only：复用已验实现补跑评审闸门，不新增实现/修复预算",
                        event="budget_gate_only", attempts_used=used, max_attempts=max_attempts)
                return True
            receipt = {
                "task_id": task_id,
                "state": "stuck",
                "reason": "attempts_exhausted",
                "blocked_reason": "max_attempts",
                "attempts_used": used,
                "attempts_total": len(ledger.get("attempts") or []),
                "max_attempts": max_attempts,
                "episode": ledger["episode"],
                "acceptance_fingerprint": acceptance_fingerprint(task),
                "standard_fingerprint": standard_fingerprint(task),
                "cost": cost_so_far,
                "cost_source": "caller" if cost_so_far is not None else "unknown",
                "updated_at": utc_now(),
            }
            write_receipt(directory / "evidence" / "receipt.json", receipt)
            ledger["skipped_reason"] = "max_attempts"
            write_ledger(directory, ledger)
            save_task(repo, task, "stuck", evidence=receipt,
                      worktree=old_record.get("worktree"), branch=old_record.get("branch"))
            (directory / "evidence" / "result.md").write_text(
                "# 未运行（尝试次数已达上限）\n\n"
                f"- 本段已用 {used}/{max_attempts} 次尝试；⛔ 续跑不是重置按钮。\n"
                "- 要重来：`run --task <id> --resume --rework`（显式丢弃旧 worktree 重来），或换一张新卡。\n",
                encoding="utf-8",
            )
            log(directory, f"STOP attempts 已达上限（{used}/{max_attempts}），不再启动新一轮",
                event="stop", reason="max_attempts", attempts_used=used, max_attempts=max_attempts)
            return False
        # 状态门（2026-11-23 加）：只有 pending 能进 run。其余态（含 stuck／committed）一律拒，
        # 要重跑须人工 `init` 重置（⛔ 别靠改 task.json 的 state 口令绕过）。
        prior_state = old_record.get("state", "pending")
        reply_info = None
        # 换段的来由（D2）：人明确换标准／明确重来 ⇒ 上一段的尝试作废，本段预算从头算。
        # ⛔ 裸 resume **不**换段——它不是重置按钮（这正是本条要修的绕过）。
        episode_reason = None
        waiting_identity = False
        resume_plan_identity = None
        resumed_identity = None
        # ⛔ 孤儿态（2026-11-25 实测）：进程被外部 kill（Ctrl-C、pkill、机器休眠）时，
        # 卡会停在 `fixing`／`implementing`／`reviewing` 这类「正在跑」的中间态——
        # 而 `--resume` 只认 `stuck`，于是这张卡**永久卡死**：run 说「只有 pending 可进」，
        # resume 说「不是 stuck」。人只能去改 task.json，那正是本件明令禁止的绕过。
        # 现在：`--resume` 也接受中间态，并明说这是「被中断的卡」而不是「停住的卡」。
        ORPHAN_STATES = {"fixing", "implementing", "reviewing", "testing", "building"}
        # `ready_to_commit` 不是孤儿态（船跑完了在等签字），但 `--rework` 的语义就是
        # 「丢掉旧 worktree 重来」——人明确要求重来，⛔ 不该被「你还没签字」拦住。
        # 裸 `--resume` 仍然拒（那会让人以为续跑能改已验收的货）。
        if prior_state == "ready_to_commit" and rework:
            log(directory, "rework over ready_to_commit：旧货作废，按你的要求重跑一遍")
            old_record["state"] = "stuck"
            prior_state = "stuck"
        if prior_state in ORPHAN_STATES and (resume or rework):
            log(directory, f"resume from interrupted（上一轮在 {prior_state} 被中断，不是 stuck）："
                           f"沿用 worktree，尝试次数不归零")
            resume = True
            # 落回 stuck，让下面的 stuck 分支照常走（复用同一套 worktree／预算逻辑）
            old_record["state"] = "stuck"
            prior_state = "stuck"
        if prior_state == "stuck" and (resume or rework):
            # --rework 单独给也当 resume 处理：它本来就是「丢掉旧 worktree 重来」，
            # ⛔ 不该因为少写一个 --resume 就什么都不做。
            resume = True
            # resume（2026-11-23 加）：复用原 worktree 与改动，⛔ 不重新 checkout、⛔ 不清空已实现的代码。
            # 这是「重跑」的唯一正确入口——`init` 是换卡集，用它来重跑会丢 worktree 字段（实测会报
            # worktree already exists）。
            log(directory, "resume from stuck（尝试次数不归零：沿用持久账本，worktree 保留）")
            # 验收标准对账（2026-11-23 晚，补已知缺口 #4）：以前无条件复用旧 worktree，
            # 人改了 acceptance／goal 再 resume，等于拿旧代码去验新标准——验过了也是假的。
            # 现在比指纹：标准变了就不许裸续跑，要么 --rework 明确重来，要么把标准改回去。
            # 指纹从 evidence/receipt.json 读：task.json 的 evidence 只是摘要，不带这个字段。
            previous_acceptance = None
            prior_receipt = directory / "evidence" / "receipt.json"
            if prior_receipt.exists():
                try:
                    previous_acceptance = read_json(prior_receipt).get("acceptance_fingerprint")
                except (json.JSONDecodeError, ValueError, OSError):
                    previous_acceptance = None
            if not previous_acceptance:
                previous_acceptance = (old_record.get("evidence") or {}).get("acceptance_fingerprint")
            current_acceptance = acceptance_fingerprint(task)
            acceptance_changed = bool(previous_acceptance and previous_acceptance != current_acceptance)
            # 自判断（2026-11-24 改，DX 批）：以前标准变了就拒跑，要人再补一个 --rework。
            # 但「标准改了」这件事机器自己看得见，⛔ 没理由让人记住两个开关的组合。
            # 现在 --resume 自己判断：验收改了丢旧舱；只改路径／命令／席次／预算就留舱换段。
            # `--rework` 保留为「强制重来」——标准没变但人就是想丢掉旧 worktree 时用。
            # 比的是「上一段是拿哪份标准跑的」，⛔ 不比回执：预算用尽那条回执会被重写成**当前**标准，
            # 用它当正本会把「标准变了」这条证据自己抹掉（2026-11-26 实测）。
            current_standard = standard_fingerprint(task)
            previous_standard = None
            for ep in reversed(ledger.get("episodes") or []):
                if ep.get("standard_fp"):
                    previous_standard = ep["standard_fp"]
                    break
            if not previous_standard and prior_receipt.exists():
                try:
                    previous_standard = read_json(prior_receipt).get("standard_fingerprint")
                except (json.JSONDecodeError, ValueError, OSError):
                    previous_standard = None
            standard_changed = bool(previous_standard and previous_standard != current_standard)
            if acceptance_changed:
                log(directory, "acceptance changed：旧 worktree 是按旧标准写的，自动按新标准重来")
                episode_reason = "acceptance_changed"
            elif standard_changed:
                # 路径／命令／席次／max_attempts 变了（验收没变）：预算换段，⛔ worktree 原位保留
                log(directory, "standard changed（路径/命令/席次）：尝试预算新起一段，worktree 保留不丢")
                episode_reason = "standard_changed"
            elif rework:
                log(directory, "rework：按你的要求丢弃旧 worktree 重来（验收标准未变）")
                episode_reason = "rework"
            previous_run = old_record.get("current_run")
            resume_plan_identity = None
            waiting_identity = (
                not (acceptance_changed or rework or standard_changed)
                and (old_record.get("evidence") or {}).get("reason") == "waiting_host_signature"
                and isinstance(previous_run, dict)
                and str(previous_run.get("task_id") or "") == task_id
                and previous_run.get("episode") == ledger["episode"]
                and previous_run.get("run_id") and previous_run.get("started_at")
            )
            resumed_identity = (
                runtime_policy.resumed_run_identity(
                    task_id, previous_run, ledger["episode"],
                    launch_id=os.environ.get("AURORA_LAUNCH_ID") or None)
                if resume and not waiting_identity
                and not (acceptance_changed or rework or standard_changed) else None
            )
            prior_receipt_for_skip = load_resume_receipt(directory, task, old_record.get("worktree"))
            if not (acceptance_changed or rework):
                skip_implement, skip_reason = can_skip_implement(
                    prior_receipt_for_skip, Path(old_record.get("worktree") or "")
                )
            # 预算闸（D2）放在 destructive 之前：没预算就别动旧 worktree。
            # 已验实现只等宿主签字时，允许补跑闸门；新的实现/修复仍受原上限约束。
            if not apply_budget(episode_reason, gate_only=waiting_identity and skip_implement):
                return EXIT_ATTEMPTS
            if acceptance_changed or rework:
                old_worktree = old_record.get("worktree")
                old_branch = old_record.get("branch")
                if old_worktree:
                    backup_dirty_worktree(Path(old_worktree), directory)
                if old_worktree:
                    lock = repo_lock(repo)
                    try:
                        run_git(repo, "worktree", "remove", "--force", str(old_worktree))
                    finally:
                        release_lock(lock)
                if old_branch:
                    lock = repo_lock(repo)
                    try:
                        run_git(repo, "branch", "-D", old_branch)
                    finally:
                        release_lock(lock)
                old_record = {}
            # 人的答复（乙批）：有就注入所有后续阶段（$AURORA_REPLY），没有就明说在裸续跑——
            # ⛔ 不因为缺答复就拒跑（人可能已在别处解决了问题），但回执要记下这次是等了谁／没等到。
            # 按阶段续跑（2026-11-24 加）：上一轮实现/build/test 都过了、只卡在评审或目标时，
            # 续跑不该再烧一遍实现器。判断放在这里，结论带进下面的循环。
            # ⛔ 只在「标准没变、worktree 没被 --rework 丢掉」时才算——重来了就没有旧结论可认。
            if not (acceptance_changed or rework):
                prior_receipt_for_skip = load_resume_receipt(directory, task, old_record.get("worktree"))
                if (isinstance(prior_receipt_for_skip, dict)
                        and prior_receipt_for_skip.get("kind") == "resume_plan"
                        and str(prior_receipt_for_skip.get("task_id") or "") == task_id
                        and prior_receipt_for_skip.get("episode_id") == ledger["episode"]
                        and all(prior_receipt_for_skip.get(name) for name in
                                ("run_id", "launch_id", "attempt_id", "started_at"))):
                    resume_plan_identity = {
                        "task_id": task_id,
                        "episode_id": ledger["episode"],
                        "episode": ledger["episode"],
                        "run_id": prior_receipt_for_skip["run_id"],
                        "launch_id": prior_receipt_for_skip["launch_id"],
                        "attempt_id": prior_receipt_for_skip["attempt_id"],
                        "started_at": prior_receipt_for_skip["started_at"],
                        "policy_version": prior_receipt_for_skip.get("policy_version")
                        or runtime_policy.POLICY_VERSION,
                    }
                skip_implement, skip_reason = can_skip_implement(
                    prior_receipt_for_skip, Path(old_record.get("worktree") or ""),
                    host_mode=task.get("implementer") == "host")
                log(directory, ("skip implement：可以跳过实现器 —— " if skip_implement
                                else "no skip：老实重跑实现器 —— ") + skip_reason,
                    event="resume_decision", skip_implement=skip_implement, reason=skip_reason)
            reply_info = read_reply(directory)
            if reply_info:
                os.environ["AURORA_REPLY"] = str(reply_info["text"])
                log(directory, f"reply from {reply_info.get('from')} at {reply_info.get('at')}（已注入 $AURORA_REPLY）")
            else:
                log(directory, "resume without reply（没有 reply.json：这次是裸续跑）")
        elif prior_state != "pending":
            print(f"state_gate: {task_id} 当前 {prior_state}，只有 pending 可进 run", file=sys.stderr)
            if prior_state == "stuck":
                print(f"  fix：这张卡停住了，要续跑用 `run --task {task_id} --resume`"
                      f"（标准改过它会自己重来；想强制丢掉旧 worktree 再加 --rework）", file=sys.stderr)
            elif prior_state == "ready_to_commit":
                print(f"  fix：这张卡已经跑完在等你签字，用 `commit --task {task_id} --yes`", file=sys.stderr)
            elif prior_state == "committed":
                print(f"  fix：已经提交过了；要重跑就换一张新卡（⛔ 别改 task.json 的 state）", file=sys.stderr)
            elif prior_state in {"fixing", "implementing", "reviewing", "testing", "building"}:
                print(f"  fix：这张卡上一轮在 {prior_state} 被中断（进程被杀），"
                      f"用 `run --task {task_id} --resume` 接着跑", file=sys.stderr)
            else:
                print(f"  fix：`init --file <卡集.json>` 换卡集会重置成 pending（⛔ 会丢 worktree 字段）", file=sys.stderr)
            return EXIT_STATE_GATE

        # ── 预算闸（D2）：pending 这条路是新开的一段（换卡集重开／首次跑）──────────
        # 换段只有三种来由，每一种都留痕（`ledger.episodes`）：换卡集重开／人改了验收标准／人明确 --rework。
        # ⛔ 裸 `--resume` **不**换段——它不是重置按钮。以前每次 resume 都把 attempts 归零，
        #    等于 max_attempts 只管第一次那一轮，续跑可以无限重来（D2 的病根）。
        if prior_state == "pending":
            if not apply_budget("initial"):
                return EXIT_ATTEMPTS
        attempts_used = len(episode_attempts(ledger, ledger["episode"]))
        if waiting_identity:
            run_identity = runtime_policy.new_run_identity(
                task_id, ledger["episode"], run_id=previous_run["run_id"],
                launch_id=os.environ.get("AURORA_LAUNCH_ID") or None,
                started_at=previous_run["started_at"],
                policy_version=previous_run.get("policy_version") or runtime_policy.POLICY_VERSION)
            run_identity["episode"] = run_identity["episode_id"]
            log(directory, "resume waiting host：沿用本轮 task/run/episode，宿主已签的票继续有效；新 launch=%s"
                % run_identity["launch_id"])
        elif resume_plan_identity is not None:
            run_identity = resume_plan_identity
            log(directory, "resume checkpoint：沿用恢复计划的 task/episode/run/started_at，"
                "复用其 launch=%s／attempt=%s；五道闸全部重跑"
                % (run_identity["launch_id"], run_identity["attempt_id"]))
        elif resumed_identity is not None:
            run_identity = resumed_identity
            log(directory, "resume same episode：沿用 task/episode/run/started_at，"
                "新 launch=%s／attempt=%s；闸门全部重跑"
                % (run_identity["launch_id"], run_identity["attempt_id"]))
        else:
            run_identity = review_run_identity(task, ledger["episode"])
        task["current_run"] = run_identity

        deadline = (
            time.monotonic() + float(task["total_timeout_seconds"])
            if task.get("total_timeout_seconds") is not None else None
        )
        worktree = old_record.get("worktree")
        branch = old_record.get("branch")
        if not worktree:
            worktree, branch, wt_mode, wt_scope = create_worktree(
                repo, task_id, task=task, whole_repo=bool(task.get("worktree_full")))
            # 稀疏／全量选择记进 task.json 可回读（B4）：⛔ 不静默——事后要能回答
            # 「这个 worktree 为什么只有半个仓」。
            task = dict(task)
            task["worktree_mode"] = wt_mode
            if wt_scope:
                task["worktree_sparse_scope"] = list(wt_scope)
            if wt_mode == "sparse":
                log(directory, "worktree sparse: 只检出 {}".format("、".join(wt_scope)))
        else:
            worktree = Path(worktree)

        worktree = str(worktree)
        worktree_path = Path(worktree)
        save_task(repo, task, "planning", worktree=worktree, branch=branch)
        log(directory, f"worktree {worktree}")
        # 更表：计划是独立版本证据，不再只是「建 worktree」的状态名。
        # 卡上 plan_command 可让强模型只读勘察并补计划；缺省从声明事实生成，不额外烧模型。
        import coordination
        active_plan = coordination.ensure_plan(repo, task)
        if task.get("plan_command") and not resume:
            plan_result = run_stage_command(directory, task, "plan", task["plan_command"],
                                            worktree_path, counts_toward_ready=False,
                                            deadline=deadline)
            if not plan_result.get("ok"):
                coordination.request_replan(repo, task, "规划命令未成功，未进入实现",
                                            ["evidence/ledger.jsonl"])
                raise AuroraError("plan_command 未成功，未进入实现",
                                  fix="看 evidence/ledger.jsonl 的 plan 阶段；修规划命令后 run --resume")
        coordination.post(repo, "captain", [task_id], "plan_ready",
                          "计划第 {} 版已交执行；验收指纹不变".format(active_plan["version"]),
                          task_id=task_id, plan_version=active_plan["version"],
                          evidence_refs=[".aurora/tasks/{}/plan.json".format(task_id)])
        log(directory, "计划第 {} 版：{}（{}）".format(
            active_plan["version"], active_plan.get("goal"), active_plan["plan_fingerprint"]),
            event="plan_ready", plan_version=active_plan["version"])

        implement = task.get("implement_command")
        # 2026-11-28 加（用户令「全批」）：**卡上写死的 implement_command 也要走通道降级**。
        # 现场：skills-disk-reclaim-p1 / aurora-refit-p1 两张卡的 implement_command 都写死了
        # 豆包 GUI 命令，而豆包后端 no_doubao_tab ⇒ 两次 run 都 step=2。crew.json 里配的
        # fallback 链管不到卡上写死的命令——这是 fallback 的覆盖盲区。
        #
        # ⚠️ 2026-11-28 第二版（第一版把自检从 383 拖到 346）：**⛔ 不在这里预探**。
        # 第一版每次 run 都真跑 probe_role（跑模型，几十秒），自检里几十张卡全被拖慢/拖挂。
        # 判据：**探活只在真失败之后做**——先按卡上的命令跑，`step` 非零才去试 fallback。
        # 这样「通道好」的路径零额外成本，「通道坏」的路径才付一次探活钱。
        _implement_fallbacks = []
        _tried_fb = set()          # 本趟船已试过的降级通道（⛔ 不反复试同一条）
        _degraded_this_attempt = False   # 每轮最多就地降级一次，⛔ 无限换下去
        _implement_current_sailor = None
        _original_sailor = None
        _active_sailor = None
        _sailor_recovery = {"running": False, "ok": False, "reason": None}
        _sailor_recovery_lock = threading.Lock()

        def _schedule_sailor_recovery():
            """降级期间后台复探原水手；不打断当前降级席，⛔ 不阻塞主循环。"""
            if not _original_sailor or not _active_sailor:
                return
            if _active_sailor.get("command") == _original_sailor.get("command"):
                return
            with _sailor_recovery_lock:
                if _sailor_recovery["running"] or _sailor_recovery["ok"]:
                    return
                _sailor_recovery["running"] = True

            def _worker():
                try:
                    import crew as _crew_recovery
                    _cand = dict(_original_sailor, role="sailor")
                    _got = _crew_recovery.probe_role(_cand)
                    with _sailor_recovery_lock:
                        _sailor_recovery["ok"] = _got.get("ok") is True
                        _sailor_recovery["reason"] = _got.get("reason")
                    if _got.get("ok") is True:
                        log(directory, "原水手后台复探成功 ⇒ 下一轮自动回切；当前降级席不打断",
                            event="sailor_recovery_ready")
                    else:
                        log(directory, "原水手后台复探仍未通过（%s）⇒ 继续降级席"
                            % (_got.get("reason") or "未说明"), event="sailor_recovery_pending")
                except Exception as exc:  # noqa: BLE001
                    with _sailor_recovery_lock:
                        _sailor_recovery["reason"] = f"{type(exc).__name__}: {exc}"
                    log(directory, "原水手后台复探异常（%s）⇒ 继续降级席" % exc)
                finally:
                    with _sailor_recovery_lock:
                        _sailor_recovery["running"] = False

            threading.Thread(target=_worker, name="aurora-sailor-recovery", daemon=True).start()

        if implement and task.get("implementer") != "host" and not _skip_sailor_probe:
            try:
                import crew as _crewmod
                _loaded = _crewmod.load(repo)
                # ⛔ crew.load 在「没有 crew.json」时返回 None（自检环境就是这样）——
                # 第一版没防，`merge_card_crew(None, task)` 抛 AttributeError，
                # 被 except 吞成一行日志，但**下游 violations 判据跟着错**，自检 39 条红。
                if not isinstance(_loaded, dict):
                    raise RuntimeError("没有 crew 配置，跳过 fallback 链")
                _state, _ov, _is_card = _crewmod.merge_card_crew(_loaded, task)
                _sailor = (_state or {}).get("sailor") or {}
                _original_sailor = dict(_sailor) if _sailor else None
                _fb = _sailor.get("fallback") or []
                # 卡内旧命令与当前水手不同源时，真失败后允许当前水手接管一次。
                # ⛔ 不预探、不改卡、不静默：只在 step 非零后真探当前水手，日志与回执留账。
                # 这修的是「改了全局席，旧卡仍写死旧通道」的覆盖盲区（61127LA）。
                if (_sailor.get("command") or "").strip():
                    _card_harness = _crewmod._harness_of(str(implement))
                    _sailor_harness = _crewmod._harness_of(str(_sailor.get("command") or ""))
                    if _card_harness != _sailor_harness:
                        _implement_current_sailor = dict(_sailor)
                # 卡内命令与当前水手同 harness 时，fallback 链同样要可用。
                # 旧版要求「同 harness 才读 fallback」，于是快照卡失败后既没有当前水手接管、
                # 也没有 fallback，直接耗到看门狗——61127LA 实证。卡级 crew 显式覆盖时仍尊重卡。
                if _fb and not _is_card:
                    _implement_fallbacks = list(_fb)
            except Exception as exc:  # noqa: BLE001
                log(directory, "卡上命令的 fallback 链读取跳过（不影响裁决）：%s" % exc)
        # 宿主实现模式（2026-11-26）：卡声明 implementer=host 时没有 implement_command 是正常的——
        # 实现不在水手席做，循环直接进「等交接单」分支（见下面 elif implementer == host）。
        if not implement and task.get("implementer") != "host":
            receipt = {
                "task_id": task_id,
                "state": "stuck",
                "reason": "adapter_missing",
                "implement": "not configured",
                "cost": cost_so_far,
                "cost_source": "caller" if cost_so_far is not None else "unknown",
                "updated_at": utc_now(),
            }
            write_receipt(directory / "evidence" / "receipt.json", receipt)
            save_task(repo, task, "stuck", evidence=receipt, worktree=worktree, branch=branch)
            (directory / "evidence" / "result.md").write_text(
                "# 未运行\n\n外部实现适配器未配置；这是停止项，不代表实现完成。\n",
                encoding="utf-8",
            )
            log(directory, "STOP adapter_missing")
            return 2

        build = task.get("build_command")
        test = task.get("test_command")
        if not build or not test:
            save_task(repo, task, "stuck", evidence={"reason": "acceptance_commands_missing"}, worktree=worktree, branch=branch)
            log(directory, "STOP build/test commands missing")
            return 2

        # 尝试循环（2026-11-23 加，L0；同日放宽：评审与目标也进循环）。
        # 以前 build/test 一过就跳出循环，评审或 goal 一挂直接 stuck——max_attempts 一次都没用上，
        # 夜间无人值守等于「稍有不顺就报废」。现在每一轮都跑到 ready 的全部条件：
        # 实现/修复 → build → test →（build/test 过了才跑评审与 goal，省钱）→ 判全绿。
        # 任何一环不过且还有剩余次数，就进下一轮跑 fix_command。
        fix = task.get("fix_command")
        max_attempts = int(task.get("max_attempts", 1))
        approval = task.get("approval_policy", "legacy_all")
        majority = approval == "majority"
        no_review = approval == "none"
        attempts = []
        implementation = None
        build_result = test_result = None
        review_results = []
        review_unavailable = []   # 判定者没跑（额度/鉴权/模型不可用），与「判了 fail」分开记
        review_votes = []         # 票面：非实质态不进 pass/fail 一致，也不触发修复
        review_stop = None
        repair_allowed = True
        acceptance_reviews = None
        reviews_pass = False
        acceptance_pass = True
        goal_result = None
        goal_status = "not_declared"
        goal_pass = True
        changes = []
        violations = []
        review_fp_drift = []
        review_failure = None
        review_block = None
        review_decisions = []
        cost_blocked = False
        cost_blocked_at = None
        resume_attempt_id = (resume_plan_identity or {}).get("attempt_id")
        while True:
            review_failure = None
            review_block = None
            review_decisions = []
            if resume_attempt_id is not None:
                run_identity["attempt_id"] = resume_attempt_id
                resume_attempt_id = None
            else:
                run_identity["attempt_id"] = runtime_policy.new_decision_id()
            task["current_run"] = run_identity
            # 成本闸（D1）：每轮开始前查一次累计花费——超了就不再启动下一轮。
            # 比的是**已知花费**：调用方声明的（--cost）＋各阶段命令自报的实测值。
            # ⛔ 没自报的那部分算未知，⛔ 不当 0 装——回执里 cost_source 会说清来源。
            effective_cost = round(
                float(ledger.get("cost_declared") or 0.0) + float(ledger.get("cost") or 0.0), 6)
            # 网关账（1.30.39）：卡写 cost_mode=gateway 时，钱以网关计数为准（引擎软账照记，两者取大）。
            # ⛔ 读不到就明说降级为软账，⛔ 不填 0 —— 「没读到」与「没花钱」是两件事（§2.386）。
            if str(task.get("cost_mode") or "").lower() == "gateway":
                _gw, _gw_why = gateway_cost(task.get("gateway_key"))
                if _gw is None:
                    log(directory, f"网关账读不到：{_gw_why}；本轮按软账判（{effective_cost}）",
                        event="cost_gate", cost_source="ledger_fallback", why=_gw_why)
                else:
                    if _gw > effective_cost:
                        log(directory, f"网关账 {_gw} 高于软账 {effective_cost}，成本闸按网关判",
                            event="cost_gate", cost_source="gateway", gateway_cost=_gw)
                        effective_cost = round(_gw, 6)
            if effective_cost > cost_ceiling:
                cost_blocked = True
                cost_blocked_at = effective_cost
                log(directory, f"STOP cost_ceiling：累计花费 {effective_cost} 已超上限 {cost_ceiling}，本轮不启动",
                    event="cost_gate", blocked_reason="cost_ceiling",
                    cost=effective_cost, ceiling=cost_ceiling)
                break
            run_index = len(attempts) + 1
            _degraded_this_attempt = False   # 每轮重置：一轮内最多就地降级一次
            # attempt 是**本段**里的第几次尝试（跨 run 连号）：resume 接着数，⛔ 不从头数。
            attempt = attempts_used + run_index
            stage = "implement" if run_index == 1 else "fix"
            # 席位粘性（1.30.39，默认开）：修复沿用实现席，⛔ 不因为换了模型把上下文与缓存全丢。
            # 只有卡上显式写 `seat_pin: false` 才允许修复换席；换席必须落日志（换席是事实，不是传言）。
            _fix = fix
            if run_index > 1 and _fix and bool(task.get("seat_pin", True)):
                _seat_impl, _seat_fix = seat_of(implement), seat_of(_fix)
                if _seat_impl and _seat_fix and _seat_impl != _seat_fix:
                    log(directory, f"席位粘性：修复沿用实现席 {_seat_impl}（卡上 fix 席是 {_seat_fix}；"
                                   f"要换席就写 seat_pin: false）", event="seat_pinned",
                        pinned=_seat_impl, dropped=_seat_fix)
                    _fix = implement
            step_command = implement if run_index == 1 else _fix
            # 降级是暂时的：原水手后台复探成功后，下一轮自动回切原命令。
            # ⛔ 不在当前命令中途强切（会丢上下文与半成品）；切换点只在两轮之间。
            if _active_sailor and _original_sailor:
                with _sailor_recovery_lock:
                    _recovered = _sailor_recovery["ok"]
                if _recovered and _active_sailor.get("command") != _original_sailor.get("command"):
                    log(directory, "原水手已恢复 ⇒ 本轮回切原水手（降级席不再沿用）",
                        event="sailor_recovered")
                    implement = _original_sailor.get("command")
                    if _original_sailor.get("fix_command"):
                        fix = _original_sailor.get("fix_command")
                    _active_sailor = dict(_original_sailor)
                    step_command = implement if run_index == 1 else (fix or implement)
            if run_index > 1 and not step_command:
                break
            if run_index == 1 and skip_implement:
                # 跳过实现器（2026-11-24 加）：上一轮实现/build/test 都过了、只卡在评审或目标，
                # 且 worktree 指纹未变。这里造一个「已通过」的合成结果，让后面的 build/test
                # 照常跑一遍确认代码还是好的——build/test 是 shell 命令，几乎免费。
                # ⛔ 不伪造 exit=0 之外的任何东西：回执里记 skipped=True，人一眼看得出这轮没跑实现器。
                log(directory, "skip implement：本轮不跑实现器，直接进 build/test 复核",
                    event="skip_implement", reason="reused_prior_implementation")
                step = {"ok": True, "exit": 0, "skipped": True,
                        "reason": "reused_prior_implementation"}
                implementation = step
                save_task(repo, task, "testing", worktree=worktree, branch=branch)
            elif task.get("implementer") == "host":
                # 宿主代实现（2026-11-26 加）：水手席实测在 30 分钟内走不到写文件
                # （慢档每回合约 2 分钟，两次 run 都零落盘）。
                # 于是允许卡声明 "implementer": "host"：循环不跑命令，等宿主把活干完，
                # 在 evidence/implement.done.json 落一份交接单，再用 run --resume 接着跑
                # build/test/评审。⛔ 不伪造实现成功：没交接单就停在 implementing，
                # 退出码 3（needs human），result.md 写清还差什么。
                save_task(repo, task, "implementing" if run_index == 1 else "fixing",
                          worktree=worktree, branch=branch)
                marker = directory / "evidence" / "implement.done.json"
                if marker.is_file():
                    handoff, handoff_error, fingerprint_verified = validate_host_handoff(
                        marker, worktree_path)
                    if handoff_error:
                        log(directory, f"STOP host 交接单校验失败：{handoff_error}",
                            event="host_handoff_invalid", blocked_reason="host_handoff_invalid")
                        return 3
                    log(directory, "host 交接单已到：按宿主声明继续 build/test（不重跑实现）",
                        event="host_implement_done", files=handoff.get("files_changed") or [],
                        fingerprint_verified=fingerprint_verified)
                    step = {"ok": True, "exit": 0, "source": "host", "skipped": True,
                            "reason": "host_implemented"}
                    implementation = step if run_index == 1 else implementation
                else:
                    (directory / "evidence" / "result.md").write_text(
                        "# 等宿主实现\n\n"
                        "本卡声明 `implementer: host`：实现不在水手席做，由宿主（人 / 主 agent）动手改代码。\n\n"
                        "宿主做完后写 `evidence/implement.done.json`（至少含 `files_changed`、`gates`、`why_host` 三键，"
                        "可选 `notes`），再 `run --resume` 接着跑 build/test/评审。\n\n"
                        "⛔ 没交接单就往下跑＝假装实现完成；闸门不认，本卡也不会 pass。\n",
                        encoding="utf-8")
                    log(directory, "STOP host_implement：等宿主改完代码并落 evidence/implement.done.json",
                        event="host_implement_required", blocked_reason="host_implement_required")
                    return 3
            else:
                save_task(repo, task, "implementing" if run_index == 1 else "fixing", worktree=worktree, branch=branch)
                step = run_stage_command(directory, task, stage, step_command, worktree_path,
                                         counts_toward_ready=False, deadline=deadline)
                # 通道分诊：有流式输出但退出码非零＝执行失败；真零输出＝通道疑似不干活。
                # 前者不再误报「零输出死通道」，后者才进入降级/复探链。
                if not step.get("ok"):
                    if int(step.get("output_lines") or 0) > 0:
                        log(directory, "实现器有流式输出（%d 行）但退出码 %s ⇒ 执行失败，不是零输出死通道"
                            % (int(step.get("output_lines") or 0), step.get("exit")),
                            event="sailor_execution_failed")
                    else:
                        log(directory, "实现器零输出且退出码 %s ⇒ 通道疑似不干活，进入降级/后台复探"
                            % step.get("exit"), event="sailor_channel_suspect")
                if run_index == 1:
                    implementation = step
                # 航中就地降级（2026-12-01 加，用户令「中途某个角色失效就自动降级，别等空航」）：
                # 旧版的 fallback 只写在**停船那一刻**（attempts 用尽之后），于是坏通道在
                # 第 1、2、3 轮被反复重跑，人看到的就是「一路等空航」。现在这一步失败
                # （含被空转看门狗判死）当场换链上的下一条，只重跑**实现**这一段，
                # ⛔ 不重跑 build/test，⛔ 不改卡上定义。
                if (not step.get("ok")) and not step.get("skipped") \
                        and _implement_fallbacks and not _degraded_this_attempt:
                    _degraded_this_attempt = True
                    try:
                        import crew as _crewmid
                        _mid_cands = []
                        for _i, _alt in enumerate(_implement_fallbacks, 1):
                            _mcmd = (_alt.get("fix_command") if run_index > 1 else None) \
                                or _alt.get("command")
                            if _mcmd and _mcmd not in _tried_fb:
                                _mid_cands.append((_i, _alt, _mcmd))
                        _mid_res = {}

                        def _mid_probe(_i, _alt):
                            _c = dict(_alt, role="sailor")
                            try:
                                _mid_res[_i] = _crewmid.probe_role(_c)
                            except Exception:  # noqa: BLE001
                                _mid_res[_i] = {"ok": False}

                        _mthreads = [threading.Thread(target=_mid_probe, args=(_i, _alt), daemon=True)
                                     for _i, _alt, _mcmd in _mid_cands]
                        for _t in _mthreads:
                            _t.start()
                        for _t in _mthreads:
                            _t.join(timeout=200)
                        for _i, _alt, _mcmd in _mid_cands:
                            if (_mid_res.get(_i) or {}).get("ok") is not True:
                                log(directory, "航中降级候选第 %d 条探活未过（%s）⇒ 看下一条"
                                    % (_i, (_mid_res.get(_i) or {}).get("reason") or "未说明"),
                                    event="sailor_mid_degrade_skip")
                                continue
                            _tried_fb.add(_mcmd)
                            log(directory,
                                "航中降级：第 %d 轮水手通道%s ⇒ 就地换 fallback 第 %d 条（%s）重跑实现"
                                % (run_index,
                                   ("空转判死" if step.get("stall_timeout") or step.get("silence_timeout")
                                    else "退出 %s" % step.get("exit")),
                                   _i, (_alt.get("model") or "?")),
                                event="sailor_mid_degrade")
                            step = run_stage_command(directory, task, stage, _mcmd,
                                                     worktree_path, counts_toward_ready=False,
                                                     deadline=deadline)
                            _active_sailor = dict(_alt)
                            _schedule_sailor_recovery()
                            break
                    except Exception as exc:  # noqa: BLE001
                        log(directory, "航中降级跳过：%s" % exc)
            save_task(repo, task, "testing", worktree=worktree, branch=branch)
            build_result = run_stage_command(directory, task, "build", build, worktree_path,
                                             counts_toward_ready=True, deadline=deadline)
            # 快道分级（2026-11-29 教师令「全批、适当激进」）：改动在白名单内、无红线、
            # 且卡声明 risk:low + smoke_command ⇒ 前台只跑 smoke，全量 test 后台补跑。
            # ⚠️ 只改「测哪些子集」，⛔ 不改判据链：smoke 红了照旧判本轮红、照旧重试。
            _pre_changes = changed_paths(worktree_path)
            _fast_ok, _fast_reason, _fast_signals = fast_lane_assess(task, _pre_changes)
            if _fast_ok and build_result["ok"]:
                log(directory, "⚡ 快道：%s；前台跑 smoke，全量 test 后台补跑" % _fast_reason,
                    event="fast_lane_enter", signals=_fast_signals)
                test_result = run_stage_command(directory, task, "smoke", task["smoke_command"],
                                                worktree_path, counts_toward_ready=True, deadline=deadline)
                # 后台补跑全量：照抄 sailor 复探的 daemon 线程模式，不阻塞主循环。
                _deferred_path = directory / "evidence" / "deferred_test.json"
                def _deferred_full():
                    try:
                        _full = run_stage_command(directory, task, "test(deferred)", test,
                                                  worktree_path, counts_toward_ready=False,
                                                  deadline=None)
                        _deferred_path.write_text(json.dumps({
                            "ok": _full["ok"], "exit": _full.get("exit"),
                            "ran_at": utc_now(), "reason": _fast_reason,
                        }, ensure_ascii=False, indent=2), encoding="utf-8")
                        if not _full["ok"]:
                            log(directory, "⚡ 后台全量补跑红了（exit=%s）：快道放行的改动仍须复核，"
                                "⛔ 别把 smoke 绿当全量绿" % _full.get("exit"),
                                event="deferred_test_failed")
                        else:
                            log(directory, "⚡ 后台全量补跑绿：快道结论得到确认", event="deferred_test_ok")
                    except Exception as exc:  # noqa: BLE001
                        log(directory, "⚡ 后台全量补跑异常：%s" % exc, event="deferred_test_error")
                threading.Thread(target=_deferred_full, name="aurora-deferred-test", daemon=True).start()
            else:
                if task.get("risk") == "low" and not _fast_ok:
                    log(directory, "⚡ risk:low 未获快道（%s）⇒ 升全量 test" % _fast_reason,
                        event="fast_lane_declined", signals=_fast_signals)
                test_result = run_stage_command(directory, task, "test", test, worktree_path,
                                                counts_toward_ready=True, deadline=deadline) if build_result["ok"] else {"ok": False, "exit": None, "skipped": True}
            _test_fp_drift = bool(
                build_result.get("tested_fingerprint_drift")
                or test_result.get("tested_fingerprint_drift"))
            tests_ok = bool(build_result["ok"] and test_result["ok"] and not _test_fp_drift)
            changes = changed_paths(worktree_path)
            external_changes = {}
            if not changes:
                _repo_root = Path(repo).resolve()
                for _root in _external_commit_roots(task):
                    if _root.resolve() == _repo_root:
                        continue
                    _ch = [c for c in changed_paths(_root) if not _is_engine_artifact(c)]
                    if _ch:
                        external_changes[str(_root)] = _ch
                if external_changes:
                    log(directory, "worktree 无改动，但外部仓有活：%s"
                        % "；".join("%s（%d 文件）" % (r, len(c))
                                   for r, c in external_changes.items()))
                else:
                    warnings.append({
                        "code": "empty_changes",
                        "detail": "worktree 与 allowed_paths 指向的仓都没有改动 ⇒ 本轮没有可提交的内容。"
                                  "若活确实干在别处，请在卡上补 commit_targets 声明「提哪些仓的哪些文件」；"
                                  "若本来就没活可干，请确认这张卡是否还需要。",
                        "fix": "补 commit_targets，或把卡标成 cancelled",
                    })
                    log(directory, "⚠️ 改动为空：worktree 与外部仓都没有可提交内容（记 empty_changes）")
            violations = scan_violations(changes, task, base=repo)
            # 评审与目标只在 build/test 过了才跑：测试就红的时候评审没有意义，先省钱。
            if tests_ok:
                goal = task.get("goal")
                goal_check = task.get("goal_check")
                goal_result = None
                if goal_check:
                    goal_result = run_stage_command(directory, task, "goal", goal_check, worktree_path,
                                                    counts_toward_ready=True, deadline=deadline)
                    goal_status = "pass" if goal_result["ok"] else "fail"
                elif goal:
                    goal_status = "ignored_no_check"
                else:
                    goal_status = "not_declared"
                goal_pass = goal_status in {"not_declared", "ignored_no_check"} or bool(goal_result and goal_result["ok"])
                write_result_draft(directory, task, run_identity, attempt, implementation,
                                   build_result, test_result, goal_result, goal_status,
                                   changes, violations)
                save_task(repo, task, "reviewing", worktree=worktree, branch=branch)
                if no_review:
                    # approval_policy=none（2026-11-23 放宽）：卡上显式声明「这活不需要独立评审」，
                    # 退化为单模型连续尝试。⛔ 这不是偷偷跳过评审——回执记 review_waived，
                    # 且 commit 仍要人工签字，不可逆动作的边界一点没松。
                    waiver_decision = review_policy.decide_review(
                        [], registered_reviewers=0, approval_policy="none")
                    attach_decision_identity(waiver_decision, task, "review_waived")
                    reviews_pass = waiver_decision["passed"]
                    acceptance_pass = True
                    review_results = []
                    acceptance_reviews = None
                    review_decisions = [waiver_decision]
                elif majority:
                    evidence_fp = review_evidence_fingerprint(directory, task, worktree_path)
                    acceptance_contract = review_contract_hash(task, "acceptance_review")
                    review_contract = review_contract_hash(task, "review")
                    acceptance_reviews = run_review_votes(
                        directory, task, "acceptance_review", worktree_path, deadline=deadline,
                        evidence_fp=evidence_fp, contract=acceptance_contract
                    )
                    post_acceptance_fp = review_evidence_fingerprint(directory, task, worktree_path)
                    if can_reuse_review_votes(acceptance_reviews, "review",
                                              post_acceptance_fp, review_contract):
                        review_results = reuse_review_stage(acceptance_reviews, "review")
                        log(directory, "评审去重：同证据、同评审命令与提示契约 ⇒ review 复用 acceptance_review 票；两阶段独立记账",
                            event="review_reused", evidence_fingerprint=post_acceptance_fp)
                    else:
                        review_results = run_review_votes(
                            directory, task, "review", worktree_path, deadline=deadline,
                            evidence_fp=post_acceptance_fp, contract=review_contract
                        )
                    reviews_pass = review_results["passed"] or review_results.get("advisory", False)
                    acceptance_pass = acceptance_reviews["passed"] or acceptance_reviews.get("advisory", False)
                    review_decisions = [acceptance_reviews, review_results]
                    _acceptance_vote_rows = acceptance_reviews.get("votes") or []
                    _majority_vote_rows = review_results.get("votes") or []
                    _acceptance_votes = [v.get("verdict", "unknown") for v in _acceptance_vote_rows]
                    _majority_votes = [v.get("verdict", "unknown") for v in _majority_vote_rows]
                    _blocking_decisions = [
                        decision for decision in (acceptance_reviews, review_results)
                        if not decision.get("passed") and not decision.get("advisory")
                    ]
                    repair_allowed = not _blocking_decisions or all(
                        decision.get("repair_allowed") for decision in _blocking_decisions)
                    review_block = (review_decision_block(_blocking_decisions[0])
                                    if _blocking_decisions else None)
                    review_failure = (_blocking_decisions[0].get("failure")
                                      if _blocking_decisions else None)
                    review_stop = (review_decision_stop(_blocking_decisions[0])
                                   if _blocking_decisions else None)
                    if _blocking_decisions:
                        log(directory, "majority 评审未放行（验收=%s；评审=%s）⇒ 停因 %s，修复许可=%s"
                            % (",".join(_acceptance_votes), ",".join(_majority_votes), review_stop,
                               repair_allowed),
                            event="review_blocked" if not repair_allowed else "review_substantive_fail",
                            acceptance_votes=_acceptance_votes, votes=_majority_votes,
                            outcome=_blocking_decisions[0]["outcome"])
                    # D5④：每票落预算账本 review_votes 数组（可审计）——并进本轮账本，
                    # 随 attempts 在同一次原子写（write_ledger）里落盘，⛔ 不另开写路径、
                    # ⛔ 不在 run_review_votes 里直接写（那样会与本轮账本写互踩、丢票）。
                    for vote_set in (acceptance_reviews, review_results):
                        ledger.setdefault("review_votes", []).extend(vote_set.get("ledger_votes") or [])
                else:
                    review_results = []
                    # 评审前先量一次被测内容指纹（2026-11-25 加，第二批）：
                    # 票要记「我评的是哪一版」。否则评审跑完、worktree 又被改过，
                    # 回执里看不出这张票评的是旧内容还是新内容——退出码对不上账。
                    reviewed_fp = worktree_fingerprint(worktree_path)
                    normalized_votes = []
                    _legacy_reviewer_ids = task.get("reviewer_ids") or []
                    _legacy_models = task.get("reviewer_models") or []
                    for index, command in enumerate(task.get("review_commands", [])):
                        result = run_stage_command(directory, task, "review", command, worktree_path,
                                                   counts_toward_ready=True, deadline=deadline)
                        reviewer_id = (_legacy_reviewer_ids[index]
                                       if index < len(_legacy_reviewer_ids) else None)
                        expected = model_pair(_legacy_models[index]) if index < len(_legacy_models) else None
                        normalized = review_policy.normalize_vote(
                            {
                                "reviewer_id": reviewer_id,
                                "output": result.get("output"),
                                "result": result,
                                "evidence_fingerprint": reviewed_fp,
                            },
                            reviewer_ids=_legacy_reviewer_ids or None,
                            expected_reviewer_id=reviewer_id,
                            expected_model=expected,
                            sailor_model=task.get("sailor_model"),
                            require_model_selfreport=bool(task.get("require_model_selfreport")),
                            independence_policy=task.get("independence_policy", "cross_vendor"),
                            current_evidence_fingerprint=reviewed_fp,
                        )
                        review_results.append({"command": command, "reviewed_fingerprint": reviewed_fp,
                                               "result": result, "normalized_vote": normalized})
                        normalized_votes.append(normalized)
                        if "waiting_host_signature" in (normalized["verdict"], normalized["status"]):
                            emit_waiting_host_summary(directory, task, {
                                "votes": normalized_votes, "evidence_fingerprint": reviewed_fp})
                    legacy_decision = review_policy.decide_review(
                        normalized_votes,
                        registered_reviewers=len(normalized_votes),
                        approval_policy=task.get("approval_policy", "legacy_all"),
                    )
                    attach_decision_identity(legacy_decision, task, "review", reviewed_fp)
                    votes = [vote["verdict"] for vote in normalized_votes]
                    review_votes = [{
                        "command": str(item.get("command"))[:120],
                        "verdict": vote["verdict"],
                        "valid": vote["valid"],
                        "channel": vote["channel"],
                        "contract": vote["contract"],
                        "identity": vote["identity"],
                        "evidence": vote["evidence"],
                    } for item, vote in zip(review_results, normalized_votes)]
                    review_unavailable = [
                        item for item, vote in zip(review_results, normalized_votes)
                        if review_policy.is_channel_failure(vote)
                    ]
                    reviews_pass = legacy_decision["passed"]
                    review_decisions = [legacy_decision]
                    repair_allowed = legacy_decision["passed"] or legacy_decision["repair_allowed"]
                    review_stop = review_decision_stop(legacy_decision)
                    review_block = review_decision_block(legacy_decision)
                    review_failure = legacy_decision["failure"]
                    if review_block:
                        log(directory, "review 未放行（%s）⇒ 停因 %s，修复许可=%s"
                            % (",".join(votes), review_stop, repair_allowed),
                            event="review_blocked" if not repair_allowed else "review_substantive_fail",
                            votes=votes, outcome=legacy_decision["outcome"])
                    acceptance_pass = True
            else:
                # 测试没过就不跑评审：本轮判红，等下一轮修完再评（省一轮评审钱）。
                reviews_pass = False
                acceptance_pass = False
                goal_status = "not_declared"
                goal_pass = False
            # 评审指纹对账（2026-11-25 加，第二批）：票上记的「我评的那一版」必须还是现在这一版。
            # 评审跑完到本轮收尾之间，worktree 若被改过（评审命令自己写了文件、或后台进程动了），
            # 那张票评的就是旧内容——退出码仍是 0，但结论对不上现在这份代码。
            # ⛔ 这不是「防作弊」，是把「票评的是哪一版」变成可机械核对的字段。
            review_fp_drift = []
            _drift_decisions = []
            if majority and tests_ok and not no_review:
                current_fp = review_evidence_fingerprint(directory, task, worktree_path)
                for vote_set, pass_key in ((acceptance_reviews, "acceptance"),
                                           (review_results, "review")):
                    if not isinstance(vote_set, dict):
                        continue
                    stage_drift = False
                    for vote in vote_set.get("votes") or []:
                        stamped = vote.get("evidence_fingerprint")
                        if stamped and stamped != current_fp:
                            stage_drift = True
                            review_fp_drift.append({
                                "stage": vote_set.get("stage"),
                                "reviewer_id": vote.get("reviewer_id"),
                                "command": str(vote.get("command"))[:120],
                                "reviewed": stamped, "current": current_fp,
                            })
                    if stage_drift:
                        drift_decision = review_policy.decide_review(
                            vote_set.get("votes") or [],
                            registered_reviewers=vote_set.get("reviewer_ids") or [],
                            approval_policy=task.get("approval_policy", "legacy_all"),
                            advisory=bool(vote_set.get("advisory")),
                            evidence_drift=True,
                        )
                        attach_decision_identity(drift_decision, task, vote_set.get("stage") or "review", current_fp)
                        vote_set["drift_decision"] = drift_decision
                        _drift_decisions.append(drift_decision)
                        if pass_key == "acceptance":
                            acceptance_pass = False
                        else:
                            reviews_pass = False
            else:
                stamped_votes = [v for v in (review_results or [])
                                 if isinstance(v, dict) and v.get("reviewed_fingerprint")]
                if stamped_votes:
                    current_fp = worktree_fingerprint(worktree_path)
                    for item in stamped_votes:
                        stamped = item.get("reviewed_fingerprint")
                        if stamped != current_fp:
                            review_fp_drift.append({
                                "stage": "review", "reviewer_id": item.get("reviewer_id"),
                                "command": str(item.get("command"))[:120],
                                "reviewed": stamped, "current": current_fp,
                            })
                    if review_fp_drift:
                        reviews_pass = False
                        legacy_drift_decision = review_policy.decide_review(
                            normalized_votes,
                            registered_reviewers=len(normalized_votes),
                            approval_policy=task.get("approval_policy", "legacy_all"),
                            evidence_drift=True,
                        )
                        attach_decision_identity(legacy_drift_decision, task, "review", current_fp)
                        _drift_decisions.append(legacy_drift_decision)
            if review_fp_drift:
                repair_allowed = False
                review_stop = "review_fingerprint_drift"
                review_block = (review_decision_block(_drift_decisions[0])
                                if _drift_decisions else {
                                    "kind": "evidence_drift", "reason": "review_fingerprint_drift",
                                    "detail": "评审票对应的内容已变化；先恢复稳定证据，不触发实现器修复",
                                })
                review_failure = next(
                    (decision.get("failure") for decision in _drift_decisions
                     if decision.get("failure")),
                    None,
                )
                log(directory, "STOP review fingerprint drift：评审票评的内容已不是当前内容",
                    event="review_fp_drift", count=len(review_fp_drift))
            # review_block/review_failure 由相应阶段的纯内核投影写入；⛔ 不在这里重判。
            # 实现/修复这一步本身也必须成功：它超时或非零退出，后面 build/test 碰巧过了也不算这轮绿
            # （旧口径如此，放宽的是「评审与目标进循环」，⛔ 不是「实现器挂了也算过」）。
            step_ok = bool(step["ok"])
            # 2026-11-29 修时序（61128SA 连跑 5 轮全绿却不靠岸的真因）：
            # 旧版把「四闸全绿＋交接单在 ⇒ 忽略实现器退出码」写在**实现器刚跑完**那一处，
            # 而 build/test/review/goal 都在它**之后**才跑 ⇒ 判据拿到的永远是上一轮的
            # reviews_pass／goal_pass（首轮甚至是初始值 False），于是 `step_exit_ignored`
            # **一次都没触发过**，日志里那几处全是 selftest 的用例名。
            # 判据必须落在**四闸都已有本轮结果**之后，也就是这里。
            # 退出码是**通道状态**，四闸是**活的状态**；两者冲突时以活为准，但必须留痕。
            if not step_ok and tests_ok and reviews_pass and acceptance_pass and goal_pass and not violations:
                _handoff_now = directory / "evidence" / "implement.done.json"
                if _handoff_now.is_file():
                    step_ok = True
                    log(directory,
                        "实现器退出码 %s，但四闸全绿＋交接单在 ⇒ 按已交付放行（通道状态不压活的状态）"
                        % step.get("exit"),
                        event="step_exit_ignored", exit=step.get("exit"))
            round_ok = step_ok and tests_ok and reviews_pass and acceptance_pass and goal_pass and not violations
            # 本轮实测花费（D1）：各阶段命令自报多少就算多少，⛔ 没自报的不当 0 装。
            round_cost, cost_reported = measure_round_cost(
                step, build_result, test_result,
                *review_outputs(review_results), *review_outputs(acceptance_reviews),
                goal_result or {},
            )
            ledger["cost"] = round(float(ledger.get("cost") or 0.0) + round_cost, 6)
            attempts.append({
                "attempt": attempt,
                "stage": stage,
                "step": step["exit"],
                "build": build_result["exit"],
                "test": test_result["exit"],
                "review": ("pass" if reviews_pass else
                           review_stop if tests_ok and review_stop else "fail"),
                "goal": goal_status,
                "ok": round_ok,
                "cost": round_cost,
            })
            # 预算账本（D2）：这一条进账本就再也删不掉——续跑接着数，⛔ 不许从头数。
            ledger.setdefault("attempts", []).append({
                "episode": ledger["episode"],
                "attempt": attempt,
                "stage": stage,
                "ok": round_ok,
                "cost": round_cost,
                "cost_reported_by": cost_reported,
                "at": utc_now(),
            })
            write_ledger(directory, ledger)
            log(directory, f"attempt {attempt}/{max_attempts} stage={stage} step={step['exit']} "
                           f"build={build_result['exit']} test={test_result['exit']} "
                           f"review={'pass' if reviews_pass else 'fail'} goal={goal_status}",
                event="attempt", attempt=attempt, max_attempts=max_attempts, stage=stage,
                step_exit=step["exit"], build_exit=build_result["exit"], test_exit=test_result["exit"],
                review="pass" if reviews_pass else "fail", goal=goal_status, ok=round_ok,
                skipped_implement=bool(step.get("skipped")),
                cost=round_cost,
                # 耗时（2026-11-24 加）：以前只能靠人肉看时间戳相减。现在直接可算。
                elapsed={"step": step.get("elapsed_seconds"),
                         "build": build_result.get("elapsed_seconds"),
                         "test": test_result.get("elapsed_seconds")})
            if round_ok or attempt >= max_attempts or not repair_allowed:
                if not repair_allowed:
                    log(directory, "STOP %s：没有有效实质 fail，禁止烧一轮实现器修复" % review_stop,
                        event="repair_blocked", blocked_reason=review_stop)
                elif review_block and review_block["kind"] != "substantive_fail":
                    log(directory, "STOP %s：%s" % (review_block["reason"], review_block["detail"]),
                        event="review_blocked", reason=review_block["reason"],
                        kind=review_block["kind"])
                break

        # D5：评审停卡的细因。四种 blocked_reason 各不相同，⛔ 不许一句通用话盖住四种情形。
        # 验收/评审两席的停因按「验收席优先」报出——两席同源同命令时停因一致，不矛盾。
        review_blocked_reason = None
        identity_check = None
        # 来源档位（1.13.0）：这是**证据强度**，不是通过与否。⛔ 别把 same_vendor 读成「独立评审」。
        independence = None
        for vote_set in (acceptance_reviews, review_results):
            if not isinstance(vote_set, dict):
                continue
            if review_blocked_reason is None and vote_set.get("blocked_reason"):
                review_blocked_reason = vote_set["blocked_reason"]
            if identity_check is None and vote_set.get("identity_check"):
                identity_check = vote_set["identity_check"]
            if independence is None and vote_set.get("independence"):
                independence = {
                    "policy": vote_set.get("independence_policy"),
                    "level": vote_set.get("independence"),
                    "same_vendor_seats": vote_set.get("same_vendor_seats"),
                    "advisory": bool(vote_set.get("advisory")),
                }

        if cost_blocked:
            # 成本闸拦下的（D1）：这一轮**没有启动**（外部命令一条没跑）。
            # ⛔ 不改裁决口径：只是把「为什么停」说清楚——blocked_reason=cost_ceiling，账本记 skipped_reason。
            receipt = {
                "task_id": task_id,
                "run_id": run_identity["run_id"],
                "episode": run_identity["episode"],
                "state": "stuck",
                "reason": "cost_ceiling",
                "blocked_reason": "cost_ceiling",
                "attempts": attempts,
                "acceptance_fingerprint": acceptance_fingerprint(task),
                "implementation": implementation,
                "build": build_result or {},
                "test": test_result or {},
                "risk": str(task.get("risk") or "high"),
                "fast_lane": False,  # cost_ceiling 停卡发生在 test 之前，无快道
                "deferred_full_test": False,
                "reviews": review_results,
                "acceptance_reviews": acceptance_reviews,
                "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
                "changes": changes,
                # 2026-11-28 加：改动为空时，外部仓里到底有没有活。
                # ⛔ 不改裁决，只让回执不再把「改在别的仓」说成「没改」。
                **({"external_changes": external_changes} if external_changes else {}),
                "violations": violations,
                "cost": cost_so_far,
                "cost_source": "caller" if cost_so_far is not None else "unknown",
                "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
                "cost_effective": cost_blocked_at,
                "cost_ceiling": cost_ceiling,
                "updated_at": utc_now(),
            }
            write_receipt(directory / "evidence" / "receipt.json", receipt)
            ledger["skipped_reason"] = "cost_ceiling"
            write_ledger(directory, ledger)
            save_task(repo, task, "stuck", evidence=receipt, worktree=worktree, branch=branch)
            (directory / "evidence" / "result.md").write_text(
                "# 天明渡航次报告\n\n"
                f"- Task: `{task_id}`\n"
                "- State: `stuck`\n"
                f"- Blocked: `cost_ceiling`（累计花费 {cost_blocked_at} > 上限 {cost_ceiling}）\n"
                f"- Attempts: {len(attempts)}/{max_attempts}\n"
                "- ⛔ 成本闸拦下的这一轮**没有启动**：外部命令一条没跑。\n",
                encoding="utf-8",
            )
            log(directory, f"STOP cost_ceiling（累计 {cost_blocked_at} > 上限 {cost_ceiling}）",
                event="stop", reason="cost_ceiling", blocked_reason="cost_ceiling",
                cost=cost_blocked_at, ceiling=cost_ceiling)
            return REASON_EXIT["cost_ceiling"]

        if not attempts[-1]["ok"]:
            # 次数用尽（或没给 fix_command 只跑了一轮）才停。细分原因留在 blocking_stage，
            # 让人一眼看出「是测试红、评审红还是目标没达成」——停因分级仍按 attempts_exhausted 归 rework。
            trivial_diag = None   # 2026-11-27：琐碎失败分诊结果，只在 tests_fail_trivial 时有值
            # 2026-11-27 加（航次 61127LD 实测）：**实现器自己挂了**这一支以前没有。
            # 现场：豆包 GUI 后端不通 ⇒ `step=2`（EXIT=2），但 build/test/review/goal 全过
            # （因为活是上一轮落的、或这卡本来就没什么可改），于是判因链一路走到 `unknown`——
            # 人看到「unknown」完全不知道是「实现器没跑起来」，会去翻代码找问题。
            # 判据：`step_ok` 假而下游全真 ⇒ 停因是 `step_fail`，⛔ 不是 unknown。
            step_ok_now = bool(step.get("ok"))
            # 2026-11-28 加：卡上写死的 implement_command 真失败了，才试 crew 的 fallback。
            # ⛔ 不在 run 开头预探（那会把自检从 383 拖到 346）；只在真失败后付一次探活钱。
            if not step_ok_now and run_index == 1 and _implement_current_sailor:
                try:
                    import crew as _crew_current
                    _cand = dict(_implement_current_sailor, role="sailor")
                    _got = _crew_current.probe_role(_cand)
                    if _got.get("ok") is True:
                        log(directory,
                            "卡上 implement_command 失败（exit=%s）⇒ 当前水手接管（%s/%s）；卡定义不改"
                            % (step.get("exit"),
                               (_implement_current_sailor.get("model") or {}).get("provider") or "?",
                               (_implement_current_sailor.get("model") or {}).get("model") or "?"))
                        step = run_stage_command(directory, task, stage,
                                                 _implement_current_sailor.get("command"),
                                                 worktree_path, counts_toward_ready=False,
                                                 deadline=deadline)
                        step_ok_now = bool(step.get("ok"))
                        step["current_sailor_takeover"] = True
                        _active_sailor = dict(_implement_current_sailor)
                        _schedule_sailor_recovery()
                    else:
                        log(directory, "当前水手接管未成行：探活未通过（%s）"
                            % (_got.get("reason") or "未说明"))
                except Exception as exc:  # noqa: BLE001
                    log(directory, "当前水手接管跳过：%s" % exc)
            # 降级链（2026-12-01 放宽，用户令「中途失效就自动降级，别等空航」）：
            # 旧版只在 run_index==1 试 fallback，于是第一轮通道挂了之后，第 2、3 轮
            # 仍按原命令重跑——同一根坏通道把人耗到 max_attempts 用尽，等于「等空航」。
            # 现在每轮都可降级；已试过的通道记在 _tried_fb 里，⛔ 不在同一趟船里反复试同一个。
            if not step_ok_now and _implement_fallbacks:
                try:
                    import crew as _crewmod2
                    _why = ("空转/静默判死" if step.get("stall_timeout") or step.get("silence_timeout")
                            else "跑挂（exit=%s）" % step.get("exit"))
                    # 并行探活（2026-12-01）：串行探 3 条候选＝最多白等 9 分钟（每条上限 180s），
                    # 那还是「等空航」。改成一齐探、按链序取第一条通过的，最坏只等一条的时间。
                    _cands = []
                    for _i, _alt in enumerate(_implement_fallbacks, 1):
                        _alt_cmd = (_alt.get("fix_command") if run_index > 1 else None) \
                            or _alt.get("command")
                        if _alt_cmd and _alt_cmd not in _tried_fb:
                            _cands.append((_i, _alt, _alt_cmd))
                    _probe_res = {}

                    def _probe_one(_i, _alt):
                        _c = dict(_alt)
                        _c["role"] = "sailor"
                        try:
                            _probe_res[_i] = _crewmod2.probe_role(_c)
                        except Exception:  # noqa: BLE001
                            _probe_res[_i] = {"ok": False}

                    _probers = [threading.Thread(target=_probe_one, args=(_i, _alt), daemon=True)
                                for _i, _alt, _cmd in _cands]
                    for _t in _probers:
                        _t.start()
                    for _t in _probers:
                        _t.join(timeout=200)
                    for _i, _alt, _alt_cmd in _cands:
                        _got = _probe_res.get(_i) or {"ok": False, "reason": "探活未回"}
                        if _got.get("ok") is True:
                            _tried_fb.add(_alt_cmd)
                            log(directory,
                                "水手通道%s ⇒ 第 %d 轮自动降级到 crew fallback 第 %d 条（%s）重跑"
                                % (_why, run_index, _i, (_alt.get("model") or "?")))
                            step = run_stage_command(directory, task, stage, _alt_cmd,
                                                     worktree_path, counts_toward_ready=False,
                                                     deadline=deadline)
                            step_ok_now = bool(step.get("ok"))
                            step["degraded_from"] = _active_sailor or _original_sailor
                            _active_sailor = dict(_alt)
                            _schedule_sailor_recovery()
                            break
                        else:
                            log(directory, "降级候选第 %d 条探活未过（%s）⇒ 看下一条"
                                % (_i, _got.get("reason") or "未说明"),
                                event="sailor_degrade_skip")
                except Exception as exc:  # noqa: BLE001
                    log(directory, "卡上命令的 fallback 重试跳过：%s" % exc)
            if not step_ok_now:
                blocking_stage = "step_fail"
                if step.get("stall_timeout"):
                    blocking_stage = "sailor_stall"
                # 2026-11-28 加（用户令「全批」）：`step_fail` 分两态。
                # 现场：61127MA（skills-disk-reclaim-p1）17 条验收全落、三席调研留档在、
                # cache-report.py 能跑，但实现器 EXIT=2 ⇒ 报 step_fail，人看到会去查通道，
                # 却看不出「活其实已交付」。有交接单就该说清这件事。
                _handoff = directory / "evidence" / "implement.done.json"
                # 2026-11-28 再补（61128SA 实测两轮）：**四闸全绿 + 交接单在 ⇒ 活确实交付**，
                # 不该因为实现器退出码非 0 就判红。
                # 现场：上游周额度耗尽，实现器每轮都退 1，但
                # `build=0 test=0 review=pass goal=pass`、selftest 436/436、指纹稳定。
                # 旧版只标 `step_fail_but_delivered` 然后停卡，人得手动 resume 才走闸门——
                # 而 resume 又会重跑一次必然失败的实现器。
                # 判据：退出码是**通道状态**，四闸是**活的状态**；两者冲突时以活为准。
                # 2026-11-29 改：「四闸全绿 ⇒ 放行」**不在这里判**——此处 build/test/review/goal
                # 还没跑，`_gates_all_green` 用的是上一轮残留值（首轮是初始值 False），
                # 所以 `step_exit_ignored` 一次都没真触发过（61128SA 五轮全绿不靠岸）。
                # 真正的放行落在 round_ok 之前、四闸都有本轮结果之后。
                # 这里只负责「有交接单就把停因说准」，⛔ 不改 step_ok_now。
                if _handoff.is_file():
                    blocking_stage = "step_fail_but_delivered"
                    log(directory,
                        "实现/修复这一步没过（exit=%s），但 evidence/implement.done.json 已在 "
                        "⇒ 活已交付，直接 run --resume 走闸门，⛔ 别重跑实现器"
                        % step.get("exit"))
                else:
                    log(directory,
                        "实现/修复这一步没过（exit=%s）：下游 build/test 碰巧过，但本轮不算绿 —— "
                        "先看实现器通道，⛔ 别去改代码"
                        % step.get("exit"))
            elif not tests_ok:
                blocking_stage = "tests_fail"
                # 2026-11-27 加（用户令「跑完但因为琐碎事项而显示搁浅，这些应该是 agent 在后端
                # 尽力达成 DX 体验的细节」）：闸红 ≠ 活错。先分诊，再决定停不停。
                # 现场（61127LC）：五个项目新件全落、四个项目测试全绿，只有 vudgio 的 4 条
                # **自洽闸**红（新件没进 CI/README/授权、6 处 text=True 缺 encoding）。
                # 机器完全能自己判、自己修，却因为 tests_fail 一律映射 rework 而整卡搁浅。
                # 分诊结果只写进回执（trivial_failure 字段），⛔ 不改裁决——自愈由下一轮
                # fix_command 或人接手执行；这里只负责把「这是琐碎事」说清楚。
                try:
                    import trivial_failure as _tf
                    _diag = _tf.classify(str(test_result.get("output") or ""))
                    if _diag.get("trivial"):
                        blocking_stage = "tests_fail_trivial"
                        trivial_diag = _diag
                        log(directory,
                            "闸红但属琐碎失败（登记/编码类）：活没干错，是手续没走完 —— %s"
                            % "；".join(f"{h['kind']}:{h['fix']}" for h in _diag["kinds"]))
                except Exception as exc:  # noqa: BLE001
                    # 分诊器坏了不许顶掉裁决，但也不许装作没发生
                    log(directory, "trivial_failure 分诊失败（按原判 tests_fail 走）：%s" % exc)
            elif violations:
                blocking_stage = "violations"
            elif not acceptance_pass:
                blocking_stage = "acceptance_vote"
            elif not reviews_pass:
                blocking_stage = review_stop or "reviews_vote"
            elif not goal_pass:
                blocking_stage = "goal"
            else:
                blocking_stage = "unknown"
            # 更表异常换手：连续两次同类验证失败，或计划外共享资源，先请船长重规划。
            # ⛔ 只改执行更表版本，不改 acceptance、不直接放行；没有重规划命令时保留证据并停卡。
            _same_failure = sum(1 for a in attempts if a.get("build") == attempts[-1].get("build")
                                and a.get("test") == attempts[-1].get("test")
                                and a.get("review") == attempts[-1].get("review")) >= 2
            if _same_failure or blocking_stage == "violations":
                coordination.request_replan(
                    repo, task, "连续同类验证失败" if _same_failure else "出现计划外路径／共享资源",
                    [".aurora/tasks/{}/evidence/ledger.jsonl".format(task_id)])
                if task.get("replan_command"):
                    _rp = run_stage_command(directory, task, "replan", task["replan_command"],
                                            worktree_path, counts_toward_ready=False,
                                            deadline=deadline)
                    if _rp.get("ok"):
                        active_plan = coordination.revise_plan(
                            repo, task, "异常证据触发重规划", changes=None)
                        log(directory, "重规划完成：第 {} 版；原验收不变".format(active_plan["version"]),
                            event="plan_revised", plan_version=active_plan["version"])
            # 停卡前也跑一次分歧闸：评审一挂就返回的话，人连「为什么挂」的诊断都拿不到。
            # 这一步只写 escalation.json 与回执，⛔ 不改裁决、⛔ 不放行。
            tests_ok_now = bool(build_result["ok"] and test_result["ok"])
            escalation = evaluate_escalation(directory, task, worktree_path, attempts, tests_ok_now,
                                             review_results, reviews_pass, goal_result, deadline=deadline)
            stop_reason = (review_block["reason"] if review_block and
                           review_block["kind"] != "substantive_fail" else "attempts_exhausted")
            save_task(repo, task, "stuck", evidence={"attempts": attempts, "reason": stop_reason,
                                                     "blocking_stage": blocking_stage,
                                                     "run_id": run_identity["run_id"],
                                                     "launch_id": run_identity["launch_id"],
                                                     "attempt_id": run_identity["attempt_id"],
                                                     "episode": run_identity["episode"],
                                                     "episode_id": run_identity["episode_id"],
                                                     "policy_version": run_identity["policy_version"]},
                      worktree=worktree, branch=branch)
            # 停卡也要有 result.md（1.30.6 补）：以前停卡只写 receipt.json，而 status／停因表
            # 一律把人指向 `evidence/result.md`——指过去是空的，等于让人白跑一趟。
            stuck_gaps = compute_gaps(task, no_review)
            write_receipt(directory / "evidence" / "receipt.json", {
                "task_id": task_id,
                "state": "stuck",
                "reason": stop_reason,
                "blocking_stage": blocking_stage,
                "run_id": run_identity["run_id"],
                "launch_id": run_identity["launch_id"],
                "attempt_id": run_identity["attempt_id"],
                "episode": run_identity["episode"],
                "episode_id": run_identity["episode_id"],
                "policy_version": run_identity["policy_version"],
                "review_failure": review_failure,
                "review_block": review_block,
                "review_decisions": review_decisions,
                # 2026-11-27 加：琐碎失败分诊结果（只在 tests_fail_trivial 时有值）。
                # 逐条给「哪一类、涉及哪些件、怎么修」，让人不用翻 traceback 就知道该补什么。
                **({"trivial_failure": trivial_diag} if trivial_diag else {}),
                "independence": independence,
                "acceptance_fingerprint": acceptance_fingerprint(task),
                # 指纹（2026-11-24 加）：resume 要靠它判断「worktree 还是不是上一轮验过的那份」。
                # 以前只有成功路径写 fingerprint，停卡路径没有，于是续跑时无从对账。
                "fingerprint": worktree_fingerprint(worktree_path),
                "attempts": attempts,
                "implementation": implementation,
                "build": build_result,
                "test": test_result,
                # 快道三字段（2026-11-29）：risk／fast_lane／deferred_full_test 可对账。
                # ⛔ 快道只换测试子集，不放宽判据；deferred 结果另落 evidence/deferred_test.json。
                "risk": str(task.get("risk") or "high"),
                "fast_lane": bool(locals().get("_fast_ok")),
                "deferred_full_test": bool(locals().get("_fast_ok")),
                "reviews": review_results,
                "review_unavailable": [
                    {"command": str(item.get("command"))[:120],
                     "output": (item["result"].get("output") or "")[:300]}
                    for item in review_unavailable
                ],
                "review_votes": review_votes,
                "review_stop_reason": review_stop,
                "repair_allowed": repair_allowed,
                "acceptance_reviews": acceptance_reviews,
                "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
                "escalation": escalation,
                "changes": changes,
                # 2026-11-28 加：改动为空时，外部仓里到底有没有活。
                # ⛔ 不改裁决，只让回执不再把「改在别的仓」说成「没改」。
                **({"external_changes": external_changes} if external_changes else {}),
                "violations": violations,
                "gaps": stuck_gaps,
                "cost": cost_so_far,
                "cost_source": "caller" if cost_so_far is not None else "unknown",
                "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
                "cost_ceiling": cost_ceiling,
                "attempts_used": attempts_used + len(attempts),
                "attempts_total": len(ledger.get("attempts") or []),
                "updated_at": utc_now(),
            })
            stuck_lines = [
                "# 天明渡航次报告",
                "",
                f"- Task: `{task_id}`",
                "- State: `stuck`",
                f"- Blocked: `{stop_reason}`",
                f"- Blocking stage: `{blocking_stage}`",
                f"- Attempts: {len(attempts)}/{max_attempts}",
                f"- Build: {'PASS' if build_result['ok'] else 'FAIL'}",
                f"- Test: {'PASS' if test_result['ok'] else 'FAIL'}",
                f"- Reviews: {'WAIVED（approval_policy=none）' if no_review else ('PASS' if reviews_pass else 'FAIL')}",
                f"- Goal: `{goal_status}`",
                f"- Escalation: `{escalation['verdict']}`",
                f"- Violations: {len(violations)}",
                f"- Changes: {len(changes)} 个文件" + ("：" if changes else "（无）"),
            ]
            for path in changes:
                stuck_lines.append(f"  - {path}")
            stuck_lines.extend(gaps_section(stuck_gaps))
            (directory / "evidence" / "result.md").write_text("\n".join(stuck_lines) + "\n",
                                                              encoding="utf-8")
            log(directory, f"STOP {stop_reason} blocking={blocking_stage}",
                event="stop", reason=stop_reason, blocking_stage=blocking_stage,
                attempts_used=len(attempts), max_attempts=max_attempts)
            # 越界优先于「重试用尽」：改动越过白名单是另一类事故，脚本该分开处理。
            if blocking_stage == "violations":
                return EXIT_VIOLATIONS
            if review_block and review_block["kind"] == "waiting_host_signature":
                if as_json:
                    print(json.dumps(read_json(directory / "evidence" / "receipt.json"),
                                     ensure_ascii=False, indent=2))
                return EXIT_NEEDS_HUMAN
            if review_block and review_block["kind"] != "substantive_fail":
                if as_json:
                    print(json.dumps(read_json(directory / "evidence" / "receipt.json"),
                                     ensure_ascii=False, indent=2))
                return EXIT_FAIL
            if as_json:
                print(json.dumps(read_json(directory / "evidence" / "receipt.json"),
                                 ensure_ascii=False, indent=2))
            return EXIT_ATTEMPTS

        # 分歧闸（L1）：抽成 evaluate_escalation，停卡路径与正常路径共用同一份诊断。
        tests_ok = bool(build_result["ok"] and test_result["ok"])
        escalation = evaluate_escalation(directory, task, worktree_path, attempts, tests_ok,
                                         review_results, reviews_pass, goal_result, deadline=deadline)

        # 反馈层（2026-11-23 加，可选）：只收建议，⛔ 退出码不计 ready、⛔ 不驱动状态。
        # 跑完做二次 diff 扫描：worktree 内任何新写入都判 feedback_side_effect——
        # 反馈阶段唯一允许的落点是任务目录的 evidence/feedback.md（在 worktree 之外）。
        feedback = task.get("feedback_command")
        feedback_info = None
        if feedback:
            feedback_result = run_stage_command(directory, task, "feedback", feedback, worktree_path,
                                                counts_toward_ready=False, deadline=deadline)
            evidence_dir = directory / "evidence"
            evidence_dir.mkdir(parents=True, exist_ok=True)
            (evidence_dir / "feedback.md").write_text(
                "# 反馈（说明性证据，⛔ 非裁决输入）\n\n"
                f"- task: `{task_id}`\n"
                f"- exit: {feedback_result['exit']}\n"
                f"- elapsed: {feedback_result['elapsed_seconds']}s\n\n"
                "```\n" + (feedback_result["output"] or "").rstrip() + "\n```\n",
                encoding="utf-8",
            )
            post_changes = changed_paths(worktree_path)
            side_effects = [path for path in post_changes if path not in changes]
            for path in side_effects:
                violations.append({"type": "feedback_side_effect", "path": path})
            feedback_info = {
                "exit": feedback_result["exit"],
                "elapsed_seconds": feedback_result["elapsed_seconds"],
                "side_effects": side_effects,
                "adopted": False,
            }
            log(directory, f"feedback exit={feedback_result['exit']} side_effects={len(side_effects)}")

        tests_pass = build_result["ok"] and test_result["ok"]
        ready = tests_pass and not violations and acceptance_pass and reviews_pass and goal_pass

        if ready:
            receipt_reason = None
        elif violations:
            receipt_reason = "violations"
        elif not tests_pass:
            receipt_reason = "tests_fail"
        elif not acceptance_pass:
            receipt_reason = "acceptance_vote"
        elif not reviews_pass:
            receipt_reason = review_stop or "reviews_vote"
        elif not goal_pass:
            receipt_reason = "goal"
        else:
            receipt_reason = "unknown"
        # 没验的（1.30.6，借 PR 证据那份「不变量→保护→证据/缺口」表的缺口那一栏；判据自拟）：
        # ⛔ 不进 ready 合取——这栏不改变放行，只让「没验」从沉默变成一行字（沉默会被读成「都验了」）。
        gaps = compute_gaps(task, no_review)
        receipt = {
            "task_id": task_id,
            "run_id": run_identity["run_id"],
            "launch_id": run_identity["launch_id"],
            "attempt_id": run_identity["attempt_id"],
            "episode": run_identity["episode"],
            "episode_id": run_identity["episode_id"],
            "policy_version": run_identity["policy_version"],
            "state": "ready_to_commit" if ready else "stuck",
            "reason": receipt_reason,
            "reply": reply_info,
            "fingerprint": worktree_fingerprint(worktree),
            "acceptance_fingerprint": acceptance_fingerprint(task),
            "standard_fingerprint": standard_fingerprint(task),
            "worktree": worktree,
            "branch": branch,
            "implementation": implementation,
            "build": build_result,
            "test": test_result,
            # 快道三字段（2026-11-29）：可对账「这张卡走了快道、全量在后台补」。
            # ⛔ 快道只换测试子集，不改 ready 合取；deferred 结果落 evidence/deferred_test.json。
            "risk": str(task.get("risk") or "high"),
            "fast_lane": bool(locals().get("_fast_ok")),
            "deferred_full_test": bool(locals().get("_fast_ok")),
            "reviews": review_results,
            "review_unavailable": [
                {"command": str(item.get("command"))[:120],
                 "output": (item["result"].get("output") or "")[:300]}
                for item in review_unavailable
            ],
            "review_votes": review_votes,
            "review_stop_reason": review_stop,
            "repair_allowed": repair_allowed,
            "review_failure": review_failure,
            "review_block": review_block,
            "review_decisions": review_decisions,
            "review_fingerprint_drift": review_fp_drift,
            "acceptance_reviews": acceptance_reviews,
            "approval_policy": task.get("approval_policy", "legacy_all"),
            "independence": independence,
            "review_waived": no_review,
            "warnings": warnings,
            "attempts": attempts,
            "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
            "escalation": escalation,
            "feedback": feedback_info,
            "changes": changes,
            **({"external_changes": external_changes} if external_changes else {}),
            "violations": violations,
            "gaps": gaps,
            "cost": cost_so_far,
            "cost_source": "caller" if cost_so_far is not None else "unknown",
            "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
            "cost_ceiling": cost_ceiling,
            "attempts_used": attempts_used + len(attempts),
            "attempts_total": len(ledger.get("attempts") or []),
            "updated_at": utc_now(),
        }
        evidence_dir = directory / "evidence"
        write_receipt(evidence_dir / "receipt.json", receipt, reason=receipt_reason)
        if feedback_info is None:
            feedback_line = "none"
        else:
            feedback_line = f"exit {feedback_info['exit']}（side_effects {len(feedback_info['side_effects'])}，未采用）"
        # 2026-11-29 分栏：result.md 只放**可独立核的事实**；评审结论／升级判词／独立性声明
        # 另写 verdict.md。旧版全塞一份，评审下一轮读到自己的 `- Reviews: FAIL` 就当证据，
        # 形成循环引用（浮龟卡六轮）。review_bridge 仍剥旧卡里的结论行，双保险。
        lines = [
            "# 天明渡航次报告（事实）",
            "",
            f"- Task: `{task_id}`",
            f"- State: `{receipt['state']}`",
            f"- Build: {'PASS' if build_result['ok'] else 'FAIL'}",
            f"- Test: {'PASS' if test_result['ok'] else 'FAIL'}",
            f"- Goal: `{goal_status}`" + ("" if goal_result is None else f"（exit {goal_result['exit']}）"),
            f"- Attempts: {len(attempts)}/{max_attempts}",
            f"- Fingerprint: `{receipt['fingerprint']}`",
            f"- Feedback: {feedback_line}",
            "",
            "> 评审结论与独立性声明见 `verdict.md`；本件只列闸门实跑结果，⛔ 不含上一轮评审意见。",
        ]
        verdict_lines = [
            "# 航次结论（不作为下一轮评审证据）",
            "",
            f"- Task: `{task_id}`",
            f"- State: `{receipt['state']}`",
            f"- Reviews: {'WAIVED（approval_policy=none）' if no_review else ('PASS' if reviews_pass else 'FAIL')}",
            f"- Acceptance votes: {'WAIVED' if no_review else ('PASS' if acceptance_pass else 'FAIL')}",
            f"- Escalation: `{escalation['verdict']}`" + (f"（{', '.join(escalation['triggers'])}）" if escalation["triggers"] else ""),
            f"- Violations: {len(violations)}",
        ]
        # 独立性声明（1.13.0）：⚠️ 弱证据要把话说在前面，⛔ 不许让回执读起来像「多方评审通过」。
        if independence and independence["level"] == "same_vendor":
            verdict_lines.append(
                f"- Independence: `same_vendor` ⚠️ {independence['same_vendor_seats']} 席与实现器同一 "
                "(provider, model)；新进程无上下文买到的是「隔离」，不是独立；本卡放行不含跨厂商证据")
        elif independence and independence["level"] == "advisory_single_model":
            verdict_lines.append(
                "- Independence: `advisory_single_model` ⚠️ 单模型串行，评审只作建议、不参与放行；"
                "放行靠人签字（commit 必须人工确认）")
        elif independence and independence["level"] == "undeclared":
            verdict_lines.append(
                "- Independence: `undeclared` 卡上没同时给 reviewer_models 与 sailor_model，未做同源判定")
        verdict_lines.append("")
        verdict_lines.extend(gaps_section(gaps)[1:])
        (evidence_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (evidence_dir / "verdict.md").write_text("\n".join(verdict_lines) + "\n", encoding="utf-8")
        save_task(repo, task, receipt["state"], evidence=receipt, worktree=worktree, branch=branch)
        log(directory, f"result {receipt['state']}",
            event="result", state=receipt["state"], attempts_used=len(attempts),
            fingerprint=receipt.get("fingerprint"))
        # 收尾结论另打一份到 stdout：log() 的回显走 stderr（那是日志该去的地方），
        # 但「这张卡最后怎么了」是命令的返回值，不是过程噪音——CI 和 `| tail` 都只收 stdout。
        # ⛔ --json 时不打：stdout 要留给那份 JSON。
        if not as_json:
            print(f"result {receipt['state']}", flush=True)
            # 靠岸说明（2026-11-25 用户令）：ready_to_commit 时不能只说「要不要交」——
            # 那人一定会回头再问「天明渡干了什么、现在这版什么情况」。当场把任务、
            # 改动、闸门、评审票、检视命令一次摆齐；同时落盘 arrival.md 供事后检视。
            # ⛔ 只在靠岸时打；stuck 的卡有 result.md + status 细说停因，别混在一起。
            if receipt["state"] == "ready_to_commit":
                report = arrival_report(receipt, task, directory=directory)
                try:
                    (evidence_dir / "arrival.md").write_text(report + "\n", encoding="utf-8")
                except OSError:
                    pass  # 报告写不进去不该让靠岸报废
                print(report, flush=True)
            # 航海日志（2026-11-25 用户令）：run 靠岸也要有 status 那块船位／星位／天光。
            # 之前这块只挂在 status 上，run 跑完只有靠岸说明——用户一直说「航海日志没显示」，
            # 根因就在这里。save_task 刚把最终 state/evidence 写回 task.json，读回来喂给同一块。
            # ⛔ --json 不打（stdout 留给机器）；--voice plain 时 nautical_block 返回空列表。
            try:
                final_record = read_json(directory / "task.json")
                for line in nautical_block(final_record, final_record.get("evidence") or {},
                                           resolve_sources(final_record, directory),
                                           effective_deliveries(read_delivery(directory)), label="run"):
                    print(line, flush=True)
            except (OSError, ValueError):
                pass  # 航海日志是语气块，读不到不该让靠岸报废
        if as_json:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
        # 终态自动回收（B1）：只落在真终态（committed／cancelled），⛔ 不碰 ready_to_commit
        # （那是待签字的一步，收了就没东西可签——理由见 AUTOCLEAN_STATES 上方那段）。
        # ⛔ 只读日志、不改裁决：回收失败不影响本次返回值。
        if receipt["state"] in AUTOCLEAN_STATES:
            try:
                reclaimed, freed = autoclean_task(repo, task_id)
                if reclaimed and not as_json:
                    print("回收  worktree 已收（{}）".format(human_size(freed)), flush=True)
            except Exception as exc:  # noqa: BLE001
                log(directory, "autoclean skipped: {}".format(exc))
    finally:
        if _lane_record is not None:
            try:
                _lane_capacity.release_lane(repo, _lane_record)
                log(directory, "航道占位已释放", event="lane_released")
            except Exception as exc:  # noqa: BLE001
                log(directory, "航道释放异常（进程退出后由死账清理兜底）：%s" % exc)
    if ready:
        return EXIT_OK
    return REASON_EXIT.get(receipt_reason, EXIT_FAIL)



def _vote_line(review_item):
    """从一条评审回执里抽出人能读的一行票面（reviewer_id + verdict + reason）。"""
    result = (review_item or {}).get("result") or {}
    body, _ = extract_assistant_text(result.get("output") or "")
    text = (body or "").strip()
    # 末行 JSON 里的 verdict/reason 才是裁决；正文里的解释也留一句。
    verdict = None
    reason = None
    reviewer = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            verdict = obj.get("verdict")
            reason = obj.get("reason")
            reviewer = obj.get("reviewer_id")
            break
    if verdict is None:
        # 没抽到票面 JSON，退回「有没有说 pass」的弱证据，并如实标注。
        low = text.lower()
        verdict = "pass" if '"verdict": "pass"' in low or '"verdict":"pass"' in low else "?"
    parts = []
    parts.append(f"verdict={verdict}")
    if reviewer:
        parts.append(f"by {reviewer}")
    if reason:
        parts.append(f"理由：{reason}")
    return "；".join(parts)


def arrival_report(receipt, task, directory=None):
    """靠岸说明：把回执里的证据聚成一段人能直接检视的话。

    2026-11-25 用户令：货到岸时不能只说「要不要交」——那样人一定会回头再问
    「天明渡到底干了什么、现在这版什么情况」。靠岸那一刻就把四件事摆齐：
      ① 这趟要做的事（任务描述／目标）
      ② 改了哪些文件（changes，逐条列出）
      ③ 每道闸的结果（build/test/review/goal + 评审票原文）
      ④ 怎么检视（diff / status / commit 三条可直接敲的命令）
    ⛔ 只读回执，不改状态、不替人签字；commit 仍要人工确认。
    """
    task_id = receipt.get("task_id") or task.get("id") or "?"
    lines = ["── 靠岸说明 · 这趟做了什么 ──"]
    goal = (task.get("goal") or "").strip()
    desc = (task.get("description") or "").strip()
    if desc:
        # 描述常有几百字（判据基准、行号全塞进去），靠岸说明只要第一句让人认出这趟干什么。
        # 完整描述在 result.md / task.json，⛔ 不在这里刷屏——那正是第十层的教训。
        first = desc.split("。")[0].strip()
        if len(first) > 120:
            first = first[:120] + "…"
        lines.append(f"任务  {first}" + ("。（全文见 result.md）" if first != desc.strip() else ""))
    if goal:
        lines.append(f"目标  {goal}")

    # ② 改了什么
    changes = receipt.get("changes") or []
    lines.append(f"改动  {len(changes)} 个文件" + ("：" if changes else "（无）"))
    for path in changes:
        lines.append(f"      · {path}")

    # ③ 各闸结果
    def _yn(flag):
        return "PASS" if flag else "FAIL"
    attempts = receipt.get("attempts") or []
    last = attempts[-1] if attempts else {}
    lines.append(
        f"闸门  build={_yn((receipt.get('build') or {}).get('ok'))} "
        f"test={_yn((receipt.get('test') or {}).get('ok'))} "
        f"review={_yn(last.get('review') == 'pass')} "
        f"goal={last.get('goal', 'not_declared')}"
    )
    lines.append(f"轮次  {len(attempts)} 轮；指纹 `{receipt.get('fingerprint', '')}`")
    gaps = receipt.get("gaps") or []
    if gaps:
        lines.append(f"没验  {len(gaps)} 条（不影响放行；逐条在 result.md「没验的」）")
    # 评审票原文：legacy_all 的 reviews 是 list(diff_task 同款)，majority 的在 ["votes"]。
    reviews = receipt.get("reviews") or []
    vote_items = reviews if isinstance(reviews, list) else (reviews.get("votes") or [])
    for item in vote_items:
        if isinstance(item, dict) and ("result" in item or "verdict" in item):
            lines.append(f"评审票  {_vote_line(item)}")
    unavailable = receipt.get("review_unavailable") or []
    if unavailable:
        lines.append(f"⚠️ 有 {len(unavailable)} 席没跑成（额度/鉴权）；放行靠的是其余席，")

    if directory is not None:
        lines.extend(quarantine_notice(directory))

    # ④ 怎么检视
    lines.append("检视  diff --task " + task_id + "        看逐文件改动")
    lines.append("      status --task " + task_id + "       看当前状态与证据路径")
    lines.append("      commit --task " + task_id + " --yes   确认无误后签字（须交互终端）")
    lines.append("回执  evidence/result.md · evidence/receipt.json · loop.log")
    return "\n".join(lines)

def _display_path(name):
    return name if name.isprintable() else json.dumps(name)


def diff_task(repo, task_id, patch=False, as_json=False):
    """看一张卡改了什么（2026-11-24 加）。

    以前 commit 前想看改动，得自己 `cd .aurora/worktrees/<id>` 再 `git diff`——而
    `commit_task` 里明明已经算过 `changed_paths` 和 `worktree_fingerprint`，数据都在手上，
    就是没给入口。「给我看改动」该是一等命令，不是让人自己去翻。

    默认给统计摘要（每个文件增删行数）；`--patch` 给完整 diff。
    ⛔ 只读：不动 worktree、不改任何状态。
    """
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        available = sorted(
            item.name for item in (repo / DEFAULT_STORE / "tasks").iterdir()
            if (item / "task.json").exists()
        ) if (repo / DEFAULT_STORE / "tasks").exists() else []
        raise AuroraError(
            f"没有这张卡：{task_id}",
            fix=("可选的卡：" + "、".join(available)) if available else "先跑 `init --file <卡集.json>`",
        )
    record = read_json(record_path)
    worktree = record.get("worktree")
    if not worktree or not Path(worktree).exists():
        raise AuroraError(
            f"{task_id} 还没有 worktree（没跑过 run）",
            fix=f"先跑 `run --task {task_id}`",
        )
    worktree_path = Path(worktree)
    changes = changed_paths(worktree_path)
    if as_json:
        print(json.dumps({
            "task_id": task_id,
            "state": record.get("state"),
            "worktree": str(worktree_path),
            "changed_paths": changes,
            "fingerprint": worktree_fingerprint(worktree_path),
        }, ensure_ascii=False, indent=2))
        return 0
    if not changes:
        print(f"{task_id}：worktree 里没有改动（和 HEAD 一致）")
        return 0
    section("货单", "diff")
    print(f"{task_id} 改了 {len(changes)} 个文件（{record.get('state')}）")
    print(f"worktree  {worktree_path}")
    print()
    new_files = sorted(_untracked_paths(worktree_path))
    # Git formats tracked paths for display. Keep printable localized names legible.
    diff_args = ("-c", "core.quotePath=false", "diff", "HEAD")
    if patch:
        # --patch：完整 diff。untracked 文件 git diff 看不到，单独列出来并提示。
        tracked = run_git(worktree_path, *diff_args)
        if tracked.returncode == 0 and tracked.stdout.strip():
            print(tracked.stdout.rstrip())
        if new_files:
            print()
            print(f"# 新增文件（git diff 不显示内容，共 {len(new_files)} 个）：")
            for name in new_files:
                print(f"#   {_display_path(name)}")
    else:
        # 默认：每个文件一行增删统计。--numstat 对 untracked 不生效，所以分开算。
        stats = run_git(worktree_path, *diff_args, "--numstat")
        seen = set()
        if stats.returncode == 0:
            for line in stats.stdout.split("\n"):
                parts = line.split("\t")
                if len(parts) != 3:
                    continue
                added, removed, name = parts
                seen.add(name)
                print(f"  +{added:<6} -{removed:<6} {_display_path(name)}")
        for name in new_files:
            if name in seen:
                continue
            line_count = 0
            try:
                line_count = len((worktree_path / name).read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                pass
            print(f"  +{line_count:<6} {'新文件':<6} {_display_path(name)}")
    print()
    print(f"看完整 diff：diff --task {task_id} --patch")
    return 0


def quarantine_catches(directory):
    """读无证渔获台账，供靠岸与 status 提醒；坏行跳过，不影响裁决。"""
    path = Path(directory) / "evidence" / "quarantine" / "manifest.jsonl"
    catches = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return catches
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("path"):
            catches.append(item)
    return catches


def quarantine_notice(directory, heading="无证渔获"):
    """人读提醒：越界不放行，但质量与潜在价值必须让用户看见。"""
    catches = quarantine_catches(directory)
    if not catches:
        return []
    lines = [f"{heading}  {len(catches)} 件（无证捕捞已拦，未进本次提交；有时会有意外惊喜）"]
    for item in catches[-5:]:
        quality = (item.get("quality") or {}).get("one_line") or "质量待核"
        lines.append(f"      · {item.get('path')}｜{quality}")
        target = item.get("diff") or item.get("archive")
        if target:
            lines.append(f"        查看  {target}")
    if len(catches) > 5:
        lines.append(f"      其余 {len(catches) - 5} 件见 evidence/quarantine/manifest.jsonl")
    lines.append("      存档不等于采纳；要收进哪件，请查看后明确选择。")
    return lines


def _block_and_archive(directory, repo_root, path, reason, record):
    """拦下一个越界/受保护的改动：**先存档，再抛**。

    2026-11-28 用户令：「对于你觉得超出修改范围、应该拦下的内容，有一个存档
    （不要全部自动删除），然后提醒用户有个违规修改，但是质量如何如何，
    达到了什么什么效果（简述），需要查看吗？」

    判据：**违规 ≠ 无价值。** 裁决照旧（不签、不提交），但被拦的东西要留证——
    删了就没有第二次判断的机会；而实测有些「违规改动」本身写得比原版好
    （61127LD 的 check.yml：把硬编码 114 改成现读+地板，方向是对的）。

    ⛔ 存档不是放行：回执里仍记 violations，卡仍停在 stuck。
    ⛔ 存档失败不许顶掉裁决：拦还是要拦，只是少一份证据。
    """
    try:
        import quarantine as _q
        rec = _q.quarantine(directory / "evidence", repo_root, path, reason,
                            note=f"卡 {record.get('id')} 的 {reason}")
        q = rec.get("quality") or {}
        # 一行提醒：说清「拦了什么、质量如何、怎么查看」
        log(directory,
            "⛔ 无证捕捞：拦下一件无证渔获（%s）：%s｜%s｜存档 %s（要看：cat %s）"
            % ("受保护路径" if reason == "protected_path" else "越界",
               path, q.get("one_line") or "无显著特征",
               rec.get("archive") or "（仅 diff）",
               rec.get("diff") or rec.get("archive") or "-"))
        return rec
    except Exception as exc:  # noqa: BLE001
        log(directory, "存档失败（裁决不受影响，仍拦）：%s" % exc)
        return None


def _external_commit_roots(record):
    """从 `allowed_paths` 反推「改动实际落在哪个 git 仓」。

    2026-11-28 加：`allowed_paths` 全在 `--repo` 之外时，worktree 里没有改动，
    commit 必须去目标仓做。这里只负责**找仓**，⛔ 不做白名单判断（那在调用方逐路径做）。

    返回去重后的 git 仓根列表，按 allowed_paths 出现顺序。

    ⚠️ 2026-11-28 修：mirror 卡实测把**主仓**（`~/<库>`）也算了进来——
    因为它的 `allowed_paths` 里有 `skills/浮龟Vudgio/` 这类主仓内的路径。
    主仓的改动是宿主改引擎留下的，⛔ 不该被这张卡顺手提交。
    判据：主仓由调用方传入并排除（见 commit_task 里的 `_repo_root` 过滤）。
    """
    roots = []
    for p in record.get("allowed_paths") or []:
        path = Path(str(p))
        # 逐级上溯找 .git（限 6 层，⛔ 不扫到根）
        for base in [path, *islice(path.parents, 6)]:
            if (base / ".git").exists():
                if base not in roots:
                    roots.append(base)
                break
    return roots


def _write_delivery_state(record_path, record, commit_result, land_result, external_repo=False):
    if isinstance(commit_result, list):
        commit_result = {"commits": commit_result}
    elif isinstance(commit_result, str) and commit_result.strip().lower() not in {
            "", "none", "skip", "skipped", "not_run", "not-run"}:
        commit_result = {"commit": commit_result}
    projection = runtime_policy.delivery_projection(commit_result, land_result, external_repo=external_repo)
    record["commit_status"] = projection["commit"]
    record["land_status"] = projection["land"]
    record["delivery"] = projection
    write_json(record_path, record)
    return projection


def _commit_entries(value):
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value
            if isinstance(item, dict) and item.get("repo") and item.get("commit")]


def _sync_committed_index(repo, directory, task_id, commit):
    index_path = repo / DEFAULT_STORE / "tasks.json"
    try:
        with _task_index_lock(repo):
            index = read_json(index_path)
            for entry in index.get("tasks") or []:
                if entry.get("id") == task_id:
                    entry["state"] = "committed"
                    entry["commit"] = commit
            write_json(index_path, index)
    except (OSError, ValueError, TypeError, AuroraError) as exc:
        log(directory, f"index sync skipped: {exc}")


def _finalize_external_commits(repo, directory, record_path, record, worktree, done):
    record["commits"] = done
    record["commit"] = ",".join(str(item["commit"]) for item in done)
    _write_delivery_state(record_path, record, done, "not_applicable", external_repo=True)
    save_task(repo, record, "committed", worktree=str(worktree), branch=record.get("branch"))
    _sync_committed_index(repo, directory, record["id"], record["commit"])
    section("入港", "commit")
    print("%s：已提交 %d 个目标仓（%s）  [committed]"
          % (record["id"], len(done), record["commit"]))
    print(f"{record['id']}：未接入 --repo 正本；改动不在本仓任务分支上，请在各目标仓按自己的流程接入。")
    return 0


def commit_task(repo, task_id, message=None, land=None):
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        raise FileNotFoundError("task not initialized")
    record = read_json(record_path)
    if record.get("state") != "ready_to_commit":
        raise RuntimeError("task is not ready_to_commit")
    prior_done = _commit_entries(record.get("commits"))
    worktree = Path(record["worktree"])
    if not worktree.exists():
        raise RuntimeError("worktree is missing")
    # 2026-11-28 修：worktree 里的引擎过程件（loop.jsonl／loop.log／evidence/ 回执）
    # 不是实现器的改动，⛔ 不该进提交闸。与 scan_violations 用同一份判据。
    changes = [c for c in changed_paths(worktree) if not _is_engine_artifact(c)]
    # 61127MA：忽略规则继承自主仓时，__pycache__ 也可能出现在 changed_paths；
    # 与 scan_violations 共用 `_is_tool_cache`（一处定义、两处共用），
    # ⛔ 不提交、⛔ 不判业务越界。
    changes = [c for c in changes if not _is_tool_cache(c)]
    # 2026-11-28 修（三张卡全撞上）：`allowed_paths` 全在 `--repo` **之外**时，
    # worktree 里永远没有改动 —— 因为改的是另一个仓（`~/gitty/L4ST-afk` 等），
    # worktree 只是主仓的检出。旧版在这里直接 `raise no changes to commit`，
    # 于是这三张卡全都「commit 不起来只好手工 git commit」。
    # 修法：worktree 无改动时，回落到**目标仓**（allowed_paths 里那些仓的 git 根）。
    # ⛔ 不是放宽白名单：下面逐路径的 allowed_paths / protected_paths 检查照旧。
    commit_root = worktree
    multi_roots = []
    if not changes:
        # ⛔ 排除主仓本身：它的改动是宿主改引擎留下的，不该被这张卡顺手提交。
        _repo_root = Path(repo).resolve()
        targets = [r for r in _external_commit_roots(record)
                   if r.resolve() != _repo_root]
        # 多仓卡（如 mirror 那张改 5 个镜像仓）：逐仓提交，⛔ 只提第一个。
        # ⚠️ 2026-11-28 修：`changed_paths` 返回的是**相对路径**（`AGENTS.md`），
        # 而 `allowed_paths` 是**绝对路径**（`~/gitty/L4ST-afk/AGENTS.md`），
        # `is_within` 比不中 ⇒ 每张卡都 `outside allowlist: AGENTS.md` 卡死。
        # 这里统一拼成绝对路径再比（⛔ 不改 is_within 的语义，它按前缀比是对的）。
        def _abs(root, names):
            # ⛔ 不用 .resolve()：macOS 上 /var 是 /private/var 的符号链接，
            # resolve 会把路径改写成 /private/var/...，而卡上的 allowed_paths 写的是 /var/...
            # ⇒ is_within 前缀比不中 ⇒ 每张卡都 `outside allowlist`（2026-11-28 实测踩到）。
            # 只用 os.path.normpath 做纯字符串归一（去 ./、折叠 ..），不碰符号链接。
            out = []
            for n in names:
                p = n if os.path.isabs(n) else str(Path(root) / n)
                out.append(os.path.normpath(p))
            return out

        pending = [(r, _abs(r, changed_paths(r))) for r in targets]
        pending = [(r, ch) for r, ch in pending if ch]
        if len(pending) > 1 or (pending and prior_done):
            multi_roots = pending
            log(directory, "worktree 无改动；目标仓 %d 个都要提：%s"
                % (len(pending), ", ".join(str(r) for r, _ in pending)))
        elif pending:
            commit_root, changes = pending[0]
            log(directory, "worktree 无改动，改在目标仓 %s（allowed_paths 在 --repo 之外）"
                % commit_root)
    if not changes and not multi_roots:
        if prior_done:
            return _finalize_external_commits(
                repo, directory, record_path, record, worktree, prior_done)
        raise RuntimeError("no changes to commit")

    # 多仓：逐仓 add+commit，最后记一个总回执（每仓的短 sha 都写进 record["commits"]）
    if multi_roots:
        body0 = message or f"aurora: {record.get('name') or task_id}"
        done = [dict(item) for item in prior_done]
        for root, ch in multi_roots:
            for path in ch:
                if not is_within(path, record["allowed_paths"]):
                    _block_and_archive(directory, root, path, "outside_allowlist", record)
                    raise RuntimeError(f"outside allowlist: {path}")
                if is_within(path, record["protected_paths"]):
                    _block_and_archive(directory, root, path, "protected_path", record)
                    raise RuntimeError(f"protected path: {path}")
            rel = [os.path.relpath(x, str(root)) for x in ch]
            _stage_changes(root, rel)
            mf = directory / ("commit-message-%s.txt" % root.name)
            mf.write_text(body0 if body0.endswith("\n") else body0 + "\n", encoding="utf-8")
            c = run_git(root, "commit", "-F", str(mf))
            if c.returncode != 0:
                raise RuntimeError(f"{root}: {c.stderr.strip()}")
            sha = (run_git(root, "rev-parse", "--short", "HEAD").stdout or "").strip()
            if not sha:
                sha = (c.stdout or "").strip().splitlines()[0] if (c.stdout or "").strip() else ""
            if not sha:
                raise RuntimeError(f"{root}: commit succeeded but no sha was reported")
            done.append({"repo": str(root), "commit": sha, "files": len(ch)})
            record["commits"] = done
            write_json(record_path, record)
            log(directory, "committed %s @ %s（%d 文件）" % (root.name, sha, len(ch)))
        return _finalize_external_commits(
            repo, directory, record_path, record, worktree, done)
    # 验收指纹对账：ready_to_commit 之后再动 worktree，提交的就不是验收过的东西（2026-11-23 补）
    reviewed = (record.get("evidence") or {}).get("fingerprint")
    # 指纹只对 worktree 有意义：目标仓（allowed_paths 在 --repo 之外）没有验收指纹可比。
    if commit_root == worktree and reviewed and worktree_fingerprint(worktree) != reviewed:
        raise RuntimeError("content_changed_after_review: worktree 内容与验收时的指纹不一致；"
                           "先 run --resume 重验，别直接 commit")
    # 2026-12-01（61128VG 实测）：`ignored_paths()` 返回**相对路径**（`cli-anything/x/internal-reviews/`），
    # 而卡上 allowed_paths 是**绝对路径**；直接比前缀永远不中 ⇒ 明明在白名单内的被忽略目录
    # 也被判 `ignored_path_outside_allowlist`，提交卡死。与下面 changes 循环同一修法：
    # 先拼主仓再比，⛔ 不拼 worktree。
    for path in ignored_paths(commit_root):
        _probe = path if os.path.isabs(path) else os.path.normpath(str(Path(repo) / path))
        if not (any(is_within(_probe, root) for root in record["allowed_paths"])
                or any(is_within(path, root) for root in record["allowed_paths"])):
            raise RuntimeError(f"ignored_path_outside_allowlist: {path}")
    for path in changes:
        # 61127MA：与 scan_violations 同一判据——changed_paths 是相对路径，
        # 卡上 allowed/protected 常是主仓绝对路径；提交闸也必须先拼主仓再比，
        # ⛔ 不把 worktree 拼进去（那永远对不上主仓白名单）。
        _probe = path if os.path.isabs(path) else os.path.normpath(str(Path(repo) / path))
        # 2026-11-27 修：这里原写 `for path_root in ...`，生成器变量叫 path_root、表达式里用的却是
        # `root` ⇒ 每次 commit 必 NameError。之前几张卡都「commit 不起来只好手工 git commit」，
        # 根因就是这一行，不是交互终端的问题。
        # is_within 的第二个参数是**白名单列表**：传字符串会按字符迭代，等于把每个字母当根，
        # 那样 `b.txt` 里的 `b` 就成了允许根——漏判比报错更危险。
        if not (is_within(_probe, record["allowed_paths"]) or is_within(path, record["allowed_paths"])):
            _block_and_archive(directory, commit_root, path, "outside_allowlist", record)
            raise RuntimeError(f"outside allowlist: {path}")
        if is_within(_probe, record["protected_paths"]) or is_within(path, record["protected_paths"]):
            _block_and_archive(directory, commit_root, path, "protected_path", record)
            raise RuntimeError(f"protected path: {path}")
    rel_changes = [os.path.relpath(x, str(commit_root)) if os.path.isabs(x) else x
                   for x in changes]
    _stage_changes(commit_root, rel_changes)
    body = message or f"aurora: {record['name'] if 'name' in record else task_id}"
    # 用 -F 落临时文件传正文：`-m` 里带反引号/换行会被 shell 解释（2026-11-27 手工提交绕的坑）。
    msg_file = directory / "commit-message.txt"
    msg_file.write_text(body if body.endswith("\n") else body + "\n", encoding="utf-8")
    commit = run_git(commit_root, "commit", "-F", str(msg_file))
    if commit.returncode != 0:
        raise RuntimeError(commit.stderr.strip())
    short = (run_git(commit_root, "rev-parse", "--short", "HEAD").stdout or "").strip()
    record["commit"] = short
    save_task(repo, record, "committed", worktree=str(worktree), branch=record.get("branch"))
    _sync_committed_index(repo, directory, task_id, short)
    head = commit.stdout.strip().splitlines()[0] if commit.stdout.strip() else "ok"
    log(directory, f"committed {short or head}")
    section("入港", "commit")
    print(f"{task_id}：已提交 {short or head} 到任务分支 {record.get('branch') or '?'}  [committed]")
    if commit_root == worktree:
        outcome = auto_land(repo, task_id, directory, enabled=(land is not False))
        record = read_json(record_path)
        _write_delivery_state(record_path, record, short, outcome)
        if outcome in ("blocked", "skipped"):
            print(f"{task_id}：提交成功，但尚未接入正本；分支已保留，处理后重跑 "
                  f"`aurora land --task {task_id}`。 [delivery=partial]")
            return EXIT_DELIVERY_PARTIAL
    else:
        _write_delivery_state(record_path, record, short, "not_applicable", external_repo=True)
        print(f"{task_id}：未接入 --repo 正本；改动已提交到外部仓 {commit_root}。 [delivery=complete]")
    return 0


def autocommit_task(repo, task_id, message=None, land=None):
    """自动提交（2026-11-29 教师令折中案）：只在条件全满足时替人按下那颗签字钮。

    ⛔ 不改 commit_task 的任何判据——它仍逐路径查白名单/保护路径、指纹对账、
    工具缓存过滤；这里只做「这张卡是否被授权自动提交 + 是否落在 git 管辖内」的
    前置闸门，过了就调同一个 commit_task。默认提交后就地接入正本；⛔ 没有 push 入口。

    授权条件（全满足才提交，否则返回 3 并说清缺哪条）：
      1. 卡上显式 `auto_commit: true`（默认 false，签字闸不动）
      2. `risk: low`（低风险；高风险的卡别想借自动提交绕过复核）
      3. 状态 ready_to_commit（四证据已由 run_task 判定全绿）
      4. 无外部仓改动（allowed_paths 指向的仓排除主仓后为空——那些 commit_task 会去
         外部仓提交，超出「git 能回滚」的本地语境，⛔ 交给人工签字）
      5. 工作区有实际业务改动（没东西可提交不算成功）
    """
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        print("autocommit: 任务不存在", file=sys.stderr)
        return 3
    record = read_json(record_path)
    refused = []
    if record.get("auto_commit") is not True:
        refused.append("卡未声明 auto_commit: true（这是签字闸的显式豁免，默认不给）")
    if str(record.get("risk") or "high").lower() != "low":
        refused.append("risk 不是 low（自动提交只给低风险卡）")
    if record.get("state") != "ready_to_commit":
        refused.append(f"状态是 {record.get('state')}，不是 ready_to_commit（四证据未全绿）")
    _repo_root = Path(repo).resolve()
    external = [r for r in _external_commit_roots(record) if r.resolve() != _repo_root]
    if external:
        refused.append("改动落在外部仓（%s）⇒ 超出本地 git 回滚语境，请人工签字"
                       % ", ".join(str(r) for r in external[:3]))
    worktree = Path(record.get("worktree") or "")
    if not worktree.exists():
        refused.append("worktree 不存在")
    else:
        changes = [c for c in changed_paths(worktree)
                   if not _is_engine_artifact(c) and not _is_tool_cache(c)]
        if not changes:
            refused.append("worktree 没有可提交的业务改动")
    if refused:
        for reason in refused:
            print("autocommit 拒：" + reason, file=sys.stderr)
        log(directory, "AUTOCOMMIT_DECLINED " + "；".join(refused), event="autocommit_declined")
        return 3
    # 全过：记下这是自动签字，再走同一个 commit_task（判据零改动）。
    log(directory, "AUTOCOMMIT 条件全满足，替人签字提交并默认接入正本（⛔ 不 push）",
        event="autocommit_granted")
    rc = commit_task(repo, task_id, message=message, land=land)
    if rc in (0, EXIT_DELIVERY_PARTIAL):
        _final = read_json(record_path)
        _worktree = shlex.quote(str(_final.get("worktree") or ""))
        _landed = _final.get("landed") or {}
        _commit = str(_final.get("commit") or "")
        _this_landed = any(_commit.startswith(str(done)) or str(done).startswith(_commit)
                           for done in (_landed.get("commits") or []) if done)
        if _this_landed:
            _undo = f"git -C {shlex.quote(str(repo))} revert {shlex.quote(str(_landed['head']))}"
            _where = "已接入正本"
        else:
            _undo = f"git -C {_worktree} reset --soft HEAD~1"
            _where = "仅提交到任务分支，尚未接入正本"
        log(directory, f"自动提交完成 sha={_final.get('commit') or '?'}；{_where}；撤销：{_undo}",
            event="autocommit_done")
        print(f"提示：自动提交完成（{_where}），⛔ 没有 push；要撤回：{_undo}")
    return rc


# ── 落地 land：把卡上已提交的活直接接入正本（2026-11-30 教师令）──────────────
#
# 现场：`commit` 只往 worktree 的分支上提交，卡进 `committed` 就停在那里，正本
#（`--repo` 当前检出的那条分支）永远看不到这批活。2026-11-29 那批来雪亭互学改进
# 就卡在 `aurora/mutual-learning-lescio-p1` 上：隔天要人先认出「这笔在哪」，再看
#「能不能整支合」——而那条分支还混着别的卡，最后只能手工挑 20 个文件搬进正本。
#
# 修法：提交之后就地 cherry-pick 进正本（默认开，`AURORA_NO_LAND=1` 或卡上
# `land: false` 关掉）。三条不硬来的边界：
#   ① 正本暂存区有任何未提交改动 ⇒ 不动（cherry-pick 与别人的手工暂存会互相污染）；
#   ② 这批要改的文件正是正本里未提交的脏文件 ⇒ 不动（会把别人的活卷进提交）；
#   ③ cherry-pick 冲突 ⇒ `--abort` 回滚干净、分支原样保留，报「可解冲突后 aurora land」。
# ⛔ 不做 merge、⛔ 不强推、⛔ 不回滚别人的提交；落完只改 task.json 的 `landed` 字段，
# 状态仍是 `committed`（状态机不为这个功能新增一态）。


def _porcelain_paths(repo):
    """`git status --porcelain` 拆成 (暂存区改动, 工作区未暂存改动)。⛔ 只读。"""
    result = run_git(repo, "status", "--porcelain")
    staged, unstaged = [], []
    if result.returncode != 0:
        return staged, unstaged
    for line in (result.stdout or "").splitlines():
        if not line.strip() or len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip()
        if " -> " in path:  # 重命名：取新路径
            path = path.split(" -> ", 1)[1].strip()
        if code.strip() == "??":  # 未跟踪不算脏到这里：land 只看会不会互相覆盖
            continue
        if code[0] not in "  ":
            staged.append(path)
        elif code[1] not in "  ":
            unstaged.append(path)
    return staged, unstaged


def _branch_only_commits(repo, branch):
    """分支上相对正本 HEAD 的独有提交（旧→新）。返回 (分叉点, [sha])。⛔ 只读。"""
    base = run_git(repo, "merge-base", "HEAD", branch)
    if base.returncode != 0:
        raise RuntimeError(f"merge-base failed: {(base.stderr or '').strip()}")
    point = (base.stdout or "").strip()
    if not point:
        raise RuntimeError("merge-base 空：正本 HEAD 与分支没有共同祖先")
    listed = run_git(repo, "rev-list", "--reverse", "{}..{}".format(point, branch))
    if listed.returncode != 0:
        raise RuntimeError(f"rev-list failed: {(listed.stderr or '').strip()}")
    return point, [x for x in (listed.stdout or "").split() if x]


def _pending_commits(repo, branch, landed_commits=()):
    """分支上尚未接入正本的提交（patch-id 等价或已登记落地均跳过）。

    为什么不用 `rev-list base..branch`：落地之后正本 HEAD 前进，分叉点没变，
    那串提交仍然「独有」——第二次 land 会把同一份改动再 cherry-pick 一遍。
    `git cherry` 按 patch-id 比；手工解冲突会改变 patch-id，另用 landed 账去重。
    """
    result = run_git(repo, "cherry", "HEAD", branch)
    if result.returncode != 0:
        raise RuntimeError(f"git cherry failed: {(result.stderr or '').strip()}")
    landed_commits = [str(sha) for sha in landed_commits if sha]
    pending = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("+"):
            sha = line.split()[1]
            if not any(sha.startswith(done) or done.startswith(sha) for done in landed_commits):
                pending.append(sha)
    return pending


def _commits_paths(repo, commits):
    """这批待接入提交一共碰了哪些文件（相对仓根的路径集合）。⛔ 只读。"""
    paths = set()
    for sha in commits:
        result = run_git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha)
        if result.returncode != 0:
            raise RuntimeError(f"diff-tree failed: {(result.stderr or '').strip()}")
        paths.update(x for x in (result.stdout or "").splitlines() if x.strip())
    return paths


def land_task(repo, task_id, as_json=False, quiet=False):
    """把这张卡已提交的活 cherry-pick 进正本当前分支。返回 0 成功／3 前置未满足。"""
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        raise FileNotFoundError("task not initialized")
    record = read_json(record_path)
    branch = record.get("branch")
    if not branch:
        raise RuntimeError("这张卡没有本仓分支（改动在外部仓的卡，落地走那家仓自己的流程）")
    landed = record.get("landed") or {}
    base, _all = _branch_only_commits(repo, branch)
    commits = _pending_commits(repo, branch, landed.get("commits") or [])
    payload = {"task": task_id, "branch": branch, "base": base[:7], "commits": []}

    if not commits:
        payload["result"] = "already"
        payload["note"] = ("正本已接入这批改动（上次接入 %s），无需重复接入"
                           % (landed.get("head") or "?")) if landed \
            else "正本已接入等价改动，无需重复接入"
        payload["delivery"] = _write_delivery_state(
            record_path, record, record.get("commit") or "skipped", "already")
        if as_json:
            print(json.dumps(payload, ensure_ascii=False))
        elif not quiet:
            print(f"{task_id}：{payload['note']}")
        return 0

    staged, unstaged = _porcelain_paths(repo)
    if staged:
        payload["result"] = "blocked"
        payload["reason"] = "正本暂存区有未提交改动：%s" % ", ".join(staged[:6])
        log(directory, "land blocked: repo index dirty (%d)" % len(staged), event="land_blocked")
        payload["delivery"] = _write_delivery_state(
            record_path, record, record.get("commit") or "skipped", "blocked")
        if as_json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"{task_id}：落地未执行——{payload['reason']}。"
                  f"先把正本那几处提交或 stash 掉，再 `aurora land --task {task_id}`",
                  file=sys.stderr)
        return 3

    touched = _commits_paths(repo, commits)
    overlap = sorted(touched & set(unstaged))
    if overlap:
        payload["result"] = "blocked"
        payload["reason"] = "正本里这些文件有未提交改动：%s" % ", ".join(overlap[:6])
        log(directory, "land blocked: overlap with dirty (%s)" % ", ".join(overlap[:6]),
            event="land_blocked")
        payload["delivery"] = _write_delivery_state(
            record_path, record, record.get("commit") or "skipped", "blocked")
        if as_json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"{task_id}：落地未执行——{payload['reason']}。", file=sys.stderr)
            for path in overlap[:20]:
                print(f"    {path}", file=sys.stderr)
            print(f"  分支 {branch} 原样保留；处理完正本再 `aurora land --task {task_id}`",
                  file=sys.stderr)
        return 3

    for sha in commits:
        picked = run_git(repo, "cherry-pick", sha)
        if picked.returncode != 0:
            aborted = run_git(repo, "cherry-pick", "--abort")
            if aborted.returncode != 0:
                run_git(repo, "cherry-pick", "--quit")
            payload["result"] = "blocked"
            payload["conflict"] = sha[:7]
            payload["reason"] = "cherry-pick %s 冲突，已 abort：%s" % (
                sha[:7], (picked.stderr or "").strip().splitlines()[-1:] or "")
            log(directory, "land conflict at %s（当前提交已 abort，此前接入点已落账）" % sha[:7],
                event="land_conflict")
            record = read_json(record_path)
            payload["delivery"] = _write_delivery_state(
                record_path, record, record.get("commit") or "skipped", "blocked")
            if as_json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                retained = "；此前已接入提交保留" if payload["commits"] else ""
                print(f"{task_id}：接入冲突（{sha[:7]}），当前冲突提交已回滚{retained}，"
                      f"分支 {branch} 原样保留。", file=sys.stderr)
                print(f"  正路子：在 worktree 里 `git rebase HEAD` 到正本，或手工解完再 "
                      f"`aurora land --task {task_id}`", file=sys.stderr)
            return 3
        short = (run_git(repo, "rev-parse", "--short", sha).stdout or "").strip() or sha[:7]
        payload["commits"].append(short)
        head = (run_git(repo, "rev-parse", "--short", "HEAD").stdout or "").strip()
        record = read_json(record_path)
        record["landed"] = {"branch": branch, "base": (landed.get("base") or base[:7]),
                            "commits": list(dict.fromkeys(
                                [*(landed.get("commits") or []), *payload["commits"]])),
                            "head": head, "at": utc_now()}
        _write_delivery_state(record_path, record, record.get("commit") or "skipped", "blocked")
        log(directory, "land checkpoint %s @ %s" % (short, head), event="land_checkpoint")

    head = (run_git(repo, "rev-parse", "--short", "HEAD").stdout or "").strip()
    record = read_json(record_path)  # 重读：cherry-pick 期间别拿旧 record 覆盖别的字段
    record["landed"] = {"branch": branch, "base": (landed.get("base") or base[:7]),
                        "commits": list(dict.fromkeys(
                            [*(landed.get("commits") or []), *payload["commits"]])),
                        "head": head, "at": utc_now()}
    payload["delivery"] = _write_delivery_state(
        record_path, record, record.get("commit") or "skipped", "landed")
    save_task(repo, record, record.get("state") or "committed", branch=branch)
    log(directory, "landed into 正本 %s（%d 提交，来自 %s）"
        % (head, len(payload["commits"]), branch), event="landed")
    payload["result"] = "landed"
    payload["head"] = head
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    elif not quiet:
        # 卡是消耗品（写卡六）：收工这行捎带一句判据上提，免得「卡里新立的边界」随卡一起烂在 .aurora 里。
        log(directory, f"岸上收工：已接入正本 {head}（{len(payload['commits'])} 个提交，cherry-pick 自 {branch}）；"
                       "判据记得上提 references（卡本身不入库）",
            event="host_land", head=head, commits=len(payload["commits"]))
        print(f"{task_id}：已接入正本 {head}（{len(payload['commits'])} 个提交，cherry-pick 自 {branch}）")
    return 0


def auto_land(repo, task_id, directory, enabled=True, quiet=False):
    """提交之后的自动落地；返回 landed／already／skipped／blocked，不连坐已成功的提交。"""
    branch = (read_json(directory / "task.json").get("branch") or "?")
    retry = f"aurora land --task {task_id}"
    if not enabled:
        reason = "--no-land"
        log(directory, f"land skipped: {reason}", event="land_skipped")
        if not quiet:
            print(f"{task_id}：按 {reason} 仅提交到任务分支 {branch}，未接入正本；接入：`{retry}`")
        return "skipped"
    if os.environ.get("AURORA_NO_LAND") == "1":
        reason = "AURORA_NO_LAND=1"
        log(directory, f"land skipped: {reason}", event="land_skipped")
        if not quiet:
            print(f"{task_id}：按 {reason} 仅提交到任务分支 {branch}，未接入正本；接入：`{retry}`")
        return "skipped"
    try:
        record = read_json(directory / "task.json")
    except (OSError, ValueError):
        record = {}
    if record.get("land") is False:
        reason = "卡上 land=false"
        log(directory, f"land skipped: {reason}", event="land_skipped")
        if not quiet:
            print(f"{task_id}：按 {reason} 仅提交到任务分支 {branch}，未接入正本；接入：`{retry}`")
        return "skipped"
    try:
        if land_task(repo, task_id, quiet=quiet) != 0:
            return "blocked"
        record = read_json(directory / "task.json")
        head = (run_git(repo, "rev-parse", "--short", "HEAD").stdout or "").strip()
        return "landed" if (record.get("landed") or {}).get("head") == head else "already"
    except Exception as exc:  # noqa: BLE001 —— 落地失败只记一笔，别把提交判成失败
        print(f"{task_id}：落地跳过：{exc}（分支仍在，可 `{retry}`）", file=sys.stderr)
        log(directory, f"land blocked: {exc}", event="land_blocked")
        return "blocked"


def worktree_is_sparse(worktree_path):
    """这个 worktree 是不是稀疏检出的（B4b，2026-11-27 加）。⛔ 只读。"""
    if not worktree_path or not Path(worktree_path).exists():
        return False
    result = run_git(Path(worktree_path), "config", "--bool", "core.sparseCheckout")
    return result.returncode == 0 and (result.stdout or "").strip() == "true"


def worktree_dirty_files(worktree_path, base=None):
    """worktree 里有未提交改动吗？返回文件清单（空列表＝干净）。

    2026-11-24 加（D3）。防的事故：`git worktree remove --force` 会连未提交改动一起丢，
    而人往往不知道里面还有东西——夜间跑完，早上 clean 一下，昨天的半成品就没了。
    ⛔ 只读，不碰盘。

    2026-11-27 补两条（B4b，稀疏检出后必须与全量判定一致）：
      ① **未跟踪目录要展开**（`-uall`）：稀疏 worktree 里新写的子树默认会被折叠成一行
         `?? dir/`，看着是一行、实际可能是一整棵新目录；展开后才能与全量的判定对齐。
      ② **已提交但未合入的改动也算脏**（给了 `base` 时）：稀疏 worktree 里文件没检出
         不代表没改过——agent 完全可以 `sparse-checkout add` 后改了再 commit。
         只看 `status` 会把这种 worktree 误判成「干净」而回收掉，连分支一起删掉。
         `base` 必须是**分叉点**（merge-base），不是 worktree 自己的 HEAD——
         `HEAD..HEAD` 永远是 0，拿它当基线等于没查。
         ⛔ `base` 由调用方按 state 决定给不给：`committed` 的卡本来就要保留分支，
         那时「有提交」是正常态，不该当脏。
    """
    if not worktree_path or not Path(worktree_path).exists():
        return []
    path = Path(worktree_path)
    result = run_git(path, "status", "--porcelain", "-uall")
    if result.returncode != 0:
        # 读不出状态时按「脏」处理：宁可不动，也不要盲删。
        return ["<status unreadable: " + (result.stderr or "").strip()[:200] + ">"]
    dirty = [line for line in (result.stdout or "").splitlines() if line.strip()]
    if base:
        ahead = run_git(path, "rev-list", "--count", "{}..HEAD".format(base))
        if ahead.returncode != 0:
            # 比不了也按脏处理：⛔ 不把「没法确认」读成「干净」。
            dirty.append("<ahead unreadable: " + (ahead.stderr or "").strip()[:200] + ">")
        else:
            try:
                count = int((ahead.stdout or "0").strip() or 0)
            except ValueError:
                count = 0
            if count:
                dirty.append("<{} commit(s) ahead of {}".format(count, base))
    return dirty


def worktree_fork_point(repo, worktree_path):
    """worktree 分支与主仓 HEAD 的分叉点（B4b 的基线）。算不出就返回 None。

    ⛔ 只读。为什么不用 worktree 自己的 HEAD：`HEAD..HEAD` 恒为 0，
    拿它当基线等于没查「有没有提交过东西」。
    ⛔ 也不能把仓库路径当 commit-ish 传给 merge-base——那会被当成一个不存在的 ref。
    先取主仓 HEAD 的 sha，再拿它跟 worktree 的 HEAD 求分叉点。
    """
    if not worktree_path or not Path(worktree_path).exists():
        return None
    head = run_git(repo, "rev-parse", "HEAD")
    if head.returncode != 0:
        return None
    repo_head = (head.stdout or "").strip()
    if not repo_head:
        return None
    result = run_git(Path(worktree_path), "merge-base", "HEAD", repo_head)
    if result.returncode != 0:
        return None
    return (result.stdout or "").strip() or None


def clean_task(repo, task_id, force=False, interactive=None, dry_run=False, quiet=False):
    """回收 worktree 与分支。

    脏保护（2026-11-24 加，D3）：worktree 里有未提交改动时，
    ⛔ 既不 remove 也不删分支——打印清单 + 给出后续选项，让人自己决定。
    只有 `--force` **且**交互确认为真才回收。`--force` 单独不够：
    非交互（stdin 关掉／不是 tty）一律不动盘。

    2026-11-27 补三个参数（B 组）：
      - `dry_run`：只列不动盘（`clean --all-clean` 必须先干跑）。
      - `quiet`：批量时逐条不刷屏，只回一个结果字。
      - `base` 判定：非 `committed` 的卡把 HEAD 基线一并交给 `worktree_dirty_files`，
        稀疏 worktree 里「已提交但未合并」的改动也算脏（B4b）。
    ⛔ 脏保护与 evidence 保护一条不改：本函数只碰 worktree 目录与分支。
    """
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        return 0
    record = read_json(record_path)
    worktree = record.get("worktree")
    branch = record.get("branch")
    state = record.get("state")
    # `committed` 的卡本来就要保留分支，「有提交」是正常态，⛔ 不当脏。
    # 其余状态用**分叉点**当基线：worktree 里已提交但未合入的改动也算脏（B4b）。
    #
    # 2026-11-28 补：`run --cost` 会把已 `committed` 的卡改回 `stuck`（成本闸停卡），
    # 于是 base 被算上，而 worktree 里那 1 个 commit 是**已交付的活**，不是半成品。
    # 判据不能用回执（`run --cost` 会把 receipt 整个重写成 {state,reason}，fingerprint 与
    # changes 都丢），改用**分支本身**：分支上已有提交 ⇒ 活已落盘，ahead 不算脏。
    _branch_has_commits = False
    if branch and worktree:
        # 2026-11-29 修判据：`rev-list --count <branch>` 数的是**分支尖端可达的全部提交**，
        # 历史底座也计入 ⇒ 任何分支都 >0，判据恒真，B4b 的 base 永远 None（岔路里的
        # 未合入提交漏判脏）。改为数「分叉点..branch」的独有提交——那才是「活已落盘」。
        _fork = worktree_fork_point(repo, worktree)
        if _fork:
            _ahead = run_git(repo, "rev-list", "--count", "{}..{}".format(_fork, branch))
            _branch_has_commits = (_ahead.returncode == 0
                                   and int((_ahead.stdout or "0").strip() or 0) > 0)
    base = None if (state == "committed" or _branch_has_commits) else worktree_fork_point(repo, worktree)
    if worktree:
        dirty = worktree_dirty_files(worktree, base=base)
        if dirty:
            if dry_run:
                if not quiet:
                    print(f"DRY 跳过 {task_id}：worktree 有 {len(dirty)} 处未提交改动，原样保留",
                          file=sys.stderr)
                return EXIT_CLEAN_DIRTY
            if interactive is None:
                interactive = sys.stdin.isatty()
            confirmed = False
            if force and interactive:
                print(f"⚠️ {task_id} 的 worktree 有 {len(dirty)} 处未提交改动：", file=sys.stderr)
                for line in dirty[:40]:
                    print(f"    {line}", file=sys.stderr)
                if len(dirty) > 40:
                    print(f"    …还有 {len(dirty) - 40} 处", file=sys.stderr)
                print("", file=sys.stderr)
                print("丢弃这些改动会永久丢失。要继续吗？输入 yes 确认：", file=sys.stderr)
                try:
                    confirmed = input().strip().lower() == "yes"
                except (EOFError, KeyboardInterrupt):
                    confirmed = False
            if not confirmed:
                # 保留 worktree 与分支，把选项摆出来——⛔ 不替人做决定。
                print(f"clean 未执行：{task_id} 的 worktree 有未提交改动，已原样保留。", file=sys.stderr)
                for line in dirty[:40]:
                    print(f"  {line}", file=sys.stderr)
                if len(dirty) > 40:
                    print(f"  …还有 {len(dirty) - 40} 处", file=sys.stderr)
                print("", file=sys.stderr)
                print("两个选项：", file=sys.stderr)
                print(f"  1) 先保住改动：git -C {worktree} stash 或 commit，再跑 clean --task {task_id}", file=sys.stderr)
                print(f"  2) 确认丢弃：aurora clean --task {task_id} --force（需在交互终端里输入 yes）", file=sys.stderr)
                log(directory, f"clean skipped: worktree dirty ({len(dirty)} files)",
                    event="clean_skipped", reason="worktree_dirty", files=len(dirty))
                return EXIT_CLEAN_DIRTY
        if dry_run:
            if not quiet:
                print(f"DRY 可收 {task_id}：worktree 干净，将回收目录与分支", file=sys.stderr)
            return 0
        # 2026-11-29 补（防呆闸）：`ready_to_commit` 的卡，若分支上还没有提交
        #（活只躺在 worktree 未暂存区），clean 会把它连活一起清掉并把 state 写成
        # `cancelled`（假记录）——61128SA 实踩。闸只拦这种「真会丢活」的形态；
        # 分支上已有提交的卡（活已落盘，只差 state 归位）仍按原路径回收。
        # autoclean 名单故意不含 `ready_to_commit`（见 AUTOCLEAN_STATES 注释），本闸同口径。
        if state == "ready_to_commit" and not _branch_has_commits and not force:
            print(f"clean 拒收 {task_id}：state=ready_to_commit，改动还没签字（commit）。",
                  file=sys.stderr)
            print(f"  正路：aurora commit --task {task_id} --yes（进 committed 后再收）", file=sys.stderr)
            print(f"  确认不要这趟的改动：aurora clean --task {task_id} --force（交互终端输 yes）",
                  file=sys.stderr)
            log(directory, "clean blocked: ready_to_commit needs commit signature",
                event="clean_blocked", reason="awaiting_commit")
            return EXIT_CLEAN_DIRTY
        lock = repo_lock(repo)
        try:
            result = run_git(repo, "worktree", "remove", str(worktree))
        finally:
            release_lock(lock)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
    elif dry_run:
        return 0
    if branch and record.get("state") != "committed":
        lock = repo_lock(repo)
        try:
            deleted = run_git(repo, "branch", "-D", branch)
            if deleted.returncode != 0:
                # 删不掉就别报成功：以前这里不看返回码，屏幕照样打 worktree cleaned（2026-11-23 补）
                raise RuntimeError(f"branch_delete_failed: {branch}: {deleted.stderr.strip()}")
        finally:
            release_lock(lock)
    # 2026-11-28 补：`save_task(..., worktree=None)` 是「不覆盖」，不是「清空」——
    # 它只在非 None 时写。于是收完目录，task.json 里的 worktree 指针还指着已删的路径，
    # 库里积了 12 张这样的卡（`committed` 却带一个不存在的 worktree）。
    # 先把它置空再交给 save_task：`dict(task)` 会带着这个 None 一起落盘。
    if record.get("state") == "committed":
        save_task(repo, record, "committed", branch=branch, clear_worktree=True)
    else:
        save_task(repo, record, "cancelled", clear_worktree=True)
    log(directory, "worktree cleaned")
    return 0


def autoclean_enabled(repo):
    """终态自动回收开没开（B1b，2026-11-27 加）。

    开关三条（优先级从高到低）：`AURORA_NO_AUTOCLEAN=1` 环境变量（本次关）＞
    `.aurora/crew.json` 的 `autoclean: false` ＞ 默认开。
    ⛔ 不许做成隐式默认且无从查证：`status` 会把当前开关状态印出来。
    """
    if os.environ.get("AURORA_NO_AUTOCLEAN", "").strip() in ("1", "true", "on"):
        return False
    try:
        crew_cfg = crew.load(repo) or {}
    except Exception:
        return True
    value = crew_cfg.get("autoclean")
    if isinstance(value, bool):
        return value
    return True


AUTOCLEAN_STATES = ("committed", "cancelled")

# ⛔ 为什么 `ready_to_commit` 不在自动回收名单里（与卡面文字的一处有意偏差，2026-11-27）：
# 卡面写的是「ready_to_commit／committed／cancelled 且 worktree 干净就回收」，但 `ready_to_commit`
# 恰恰是**还没终态**的那一步——`commit` 要从这个 worktree 取改动、还要对指纹，
# 而 `clean_task` 对非 `committed` 的卡会把 state 写成 `cancelled`。
# 在那个点自动回收 = 人一回头就没东西可签，卡还被静默改成「已取消」。
# 那不是「回收磁盘」，是把待签字的活弄丢——直接撞底线二（现有行为不被改坏）。
# 所以自动回收只落在真正终态的两态；`ready_to_commit` 的 worktree 由人 commit 后自然进入
# `committed`，那时才收。`stuck` 同样不收（可能留现场待人看）。


def autoclean_task(repo, task_id, enabled=None):
    """任务进终态且 worktree 干净时，自动回收 worktree 与分支（B1，2026-11-27 加）。

    为什么要有这一层：并行 worktree 只增不减，`.aurora` 实测 3.8 GB／129,539 文件。
    卡跑完人往往忘了 `clean`，磁盘就一直在涨。

    四条硬约束（⛔ 一条不改）：
      1. **复用 `clean_task`**：⛔ 不另写第二套回收逻辑——脏保护、分支保留、
         `clean_skipped`／`worktree_dirty` 事件与 `EXIT_CLEAN_DIRTY` 全走同一条路。
      2. `committed` 保留分支（`clean_task` 现有语义就是如此）。
      3. `stuck` ⛔ 不自动回收——可能留现场待人看。
      4. 日志里点名 task_id 与释放体积，便于事后核对。

    ⛔ evidence 一件不删：`clean_task` 只碰 worktree 目录与分支。
    返回 (是否回收, 释放字节数)。
    """
    if enabled is None:
        enabled = autoclean_enabled(repo)
    if not enabled:
        return False, 0
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        return False, 0
    try:
        record = read_json(record_path)
    except (OSError, ValueError):
        return False, 0
    if record.get("state") not in AUTOCLEAN_STATES:
        return False, 0
    worktree = record.get("worktree")
    if not worktree or not Path(worktree).exists():
        return False, 0
    # 先量体积再回收（回收后就量不到了）。
    freed = 0
    for path in Path(worktree).rglob("*"):
        try:
            if path.is_file():
                freed += path.stat().st_size
        except OSError:
            continue
    # 非交互、不 force：脏的卡会走 clean_task 的脏保护分支（返回 EXIT_CLEAN_DIRTY）。
    code = clean_task(repo, task_id, force=False, interactive=False)
    if code == 0:
        log(directory, "autoclean: 终态自动回收 {}（释放 {}）".format(task_id, human_size(freed)),
            event="autoclean", state=record.get("state"), freed_bytes=freed)
        return True, freed
    return False, 0


def clean_all(repo, dry_run=True, interactive=None):
    """批量回收：逐条走现有脏保护（B3，2026-11-27 加）。

    规矩：
      - **必须先干跑**：`dry_run=True` 时只列不动盘（CLI 默认就是干跑）。
      - 干净的收，脏的跳过并列出——脏保护原样不动，⛔ 不因为「批量」就放宽确认。
      - 真删仍只在交互终端下进行（沿用 D3 的 interactive 判定）。
    ⛔ evidence 一件不删：每条都走 `clean_task`，它只碰 worktree 目录与分支。
    """
    tasks_root = repo / DEFAULT_STORE / "tasks"
    if not tasks_root.is_dir():
        print("没有任务目录：{} 不存在".format(tasks_root), file=sys.stderr)
        return 0
    if interactive is None:
        interactive = sys.stdin.isatty()
    cleaned, skipped, empty = [], [], []
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists():
            continue
        try:
            record = read_json(record_path)
        except (OSError, ValueError):
            continue
        task_id = str(record.get("id") or directory.name)
        worktree = record.get("worktree")
        if not worktree or not Path(worktree).exists():
            empty.append(task_id)
            continue
        code = clean_task(repo, task_id, force=False, interactive=interactive, dry_run=dry_run)
        if code == 0:
            cleaned.append(task_id)
        elif code == EXIT_CLEAN_DIRTY:
            skipped.append(task_id)
    verb = "可收" if dry_run else "已收"
    print("{} {} 张：{}".format(verb, len(cleaned), "、".join(cleaned) if cleaned else "（无）"))
    if skipped:
        print("跳过 {} 张（worktree 脏，原样保留）：{}".format(len(skipped), "、".join(skipped)),
              file=sys.stderr)
    if empty:
        print("无 worktree {} 张：{}".format(len(empty), "、".join(empty)))
    if dry_run and cleaned:
        print("\n这是干跑，盘上一件未动。真收：`aurora clean --all-clean --yes`（需在交互终端）",
              file=sys.stderr)
    return 0 if not skipped else EXIT_CLEAN_DIRTY


def clean_orphans(repo, prune=False):
    """孤儿登记清理（B5，2026-11-27 加）：先只列，确认后才 prune。

    ⛔ 第一步里就 prune；⛔ prune 掉路径仍存在的条目（`git worktree prune` 自己就只清
    路径不在的，但本件在调用前再筛一道，把「哪些会被清」先印出来）。
    """
    orphans = orphan_worktrees(repo)
    if not orphans:
        print("没有孤儿登记：登记在册的 worktree 路径都在盘上")
        return 0
    print("登记在册但路径已不在：{} 条".format(len(orphans)))
    for item in orphans:
        print("  {}  {}".format(item["branch"] or "（无分支）", item["path"]))
    if not prune:
        print("\n这是只读第一步，一条都没清。确认后：`aurora clean --orphans --prune`", file=sys.stderr)
        return 0
    lock = repo_lock(repo)
    try:
        result = run_git(repo, "worktree", "prune")
    finally:
        release_lock(lock)
    if result.returncode != 0:
        print("prune 失败：{}".format((result.stderr or "").strip()), file=sys.stderr)
        return EXIT_FAIL
    print("已 prune {} 条孤儿登记".format(len(orphans)))
    return 0


def _optional_enhancements(repo):
    """只读探测**已经接上**的可选增强（C 组优雅降级，2026-11-28）。

    核心能力只依赖 Python 3 与 Git。这里复用 `crew_harness.detect_harnesses()`：
    找到已知 CLI 时，`crew assign` 会启用自动识别与候选推荐；找不到就退回手填命令。
    ⛔ 不装包、不联网、不改配置、不收集凭据；⛔ 不把「装了 CLI」说成「模型可用」。
    返回 [(名称, 是否可用, 缺失说明)]，顺序固定，便于 doctor 逐条打印。
    """
    try:
        import crew_harness
        found = crew_harness.detect_harnesses()
        names = "、".join(item["name"] for item in found)
        return [("harness 选角自动探测", bool(found), names or "PATH 里已知的 harness CLI")]
    except Exception:  # noqa: BLE001 - 探测失败退回手填，核心不受影响
        return [("harness 选角自动探测", False, "crew_harness 或 PATH 里已知的 harness CLI")]


def doctor(repo, as_json=False):
    """只读诊断：哪里没接好 + 怎么修（A·B4，2026-11-27 加）。

    查四件：四席可用性／路径可写／演示卡可跑／当前 harness 日志通道。
    ⛔ 不改配置、不收集凭据、不装包、不联网。每条问题都带 `fix:`——拒绝必带出路。
    """
    checks = []

    def add(level, name, detail, fix=None):
        checks.append({"level": level, "name": name, "detail": detail, "fix": fix})

    # ① 四席可用性（浅探活：只查可执行文件，不跑模型、不花钱）
    try:
        crew_cfg = crew.load(repo)
    except Exception as exc:  # noqa: BLE001
        crew_cfg = None
        add("warn", "船员配置", "读不出来：{}".format(exc),
            "检查 {} 是不是合法 JSON".format(crew.crew_path(repo)))
    if not crew_cfg:
        add("error", "船员配置", "还没选角（{} 不存在）".format(crew.crew_path(repo)),
            "`aurora crew assign --say \"船长用 <模型>\" --say \"水手 <模型>\"`")
    else:
        missing = crew.missing_roles(crew_cfg)
        if missing:
            add("error", "必填角色", "缺：{}".format("、".join(missing)),
                "`aurora crew assign` 补上这两席（缺了发船会在船员闸被拦）")
        try:
            shallow = crew.probe(crew_cfg, deep=False)
        except Exception as exc:  # noqa: BLE001
            shallow = {"roles": {}}
            add("warn", "四席探活", "浅探活跑不起来：{}".format(exc),
                "先跑 `aurora crew probe` 看具体哪一席报错")
        for role, info in (shallow.get("roles") or {}).items():
            if info.get("ok"):
                add("ok", "席位 {}".format(role), "可执行文件在：{}".format(info.get("exe") or "?"))
            else:
                add("error", "席位 {}".format(role), info.get("reason") or "不可用",
                    "`aurora crew assign --say \"{} 用 <另一个模型>\"` 换一席，"
                    "或先把那个 CLI 装进 PATH".format(role))

    # ② 路径可写：doctor 声明只读，⛔ 不建 .aurora、不落探针文件。
    # 已存在的库查库目录；新库查最近的现有父目录。os.access 只是提示，不冒充写入实测。
    store = repo / DEFAULT_STORE
    probe_dir = store if store.is_dir() else repo
    while not probe_dir.exists() and probe_dir != probe_dir.parent:
        probe_dir = probe_dir.parent
    if not probe_dir.is_dir():
        add("error", "库路径", "找不到可检查的现有目录：{}".format(probe_dir),
            "先确认 --repo 指向一个真实目录")
    elif os.access(probe_dir, os.W_OK):
        add("ok", "库路径权限", "{} 当前可写（只读检查，未落探针）".format(probe_dir))
    else:
        add("error", "库路径权限", "{} 当前不可写".format(probe_dir),
            "检查目录权限，或把仓库换到一个可写位置")
    try:
        repo_head = run_git(repo, "rev-parse", "--show-toplevel")
        if repo_head.returncode == 0:
            add("ok", "git 仓库", (repo_head.stdout or "").strip())
        else:
            add("error", "git 仓库", "这里不是 git 仓库，开不了 worktree",
                "`git init` 后先做一次提交（worktree 要从 HEAD 开）")
    except Exception as exc:  # noqa: BLE001
        add("error", "git 仓库", "git 跑不起来：{}".format(exc), "确认 git 在 PATH 里")

    # ③ 演示卡可跑（只查在不在、形状对不对，⛔ 不真跑）
    demo = SKILL_ROOT / "tasks.example.json"
    if not demo.exists():
        add("warn", "演示卡", "{} 不在（发布包里应该有）".format(demo),
            "从仓库重新取一份 tasks.example.json")
    else:
        try:
            body = read_json(demo)
            tasks = body.get("tasks") or []
            for item in tasks:
                validate_task(item)
            add("ok", "演示卡", "{} 张，字段校验通过".format(len(tasks)))
        except (OSError, ValueError) as exc:
            add("error", "演示卡", "读不出或字段不对：{}".format(exc),
                "`init --file tasks.example.json` 前先修那份 JSON")

    # ④ 可选增强（try-detect；缺了静默降级，只在诊断里记一行）
    for name, available, missing in _optional_enhancements(repo):
        if available:
            add("ok", "可选增强", "{} 可用：{}（crew assign 自动识别与候选推荐）".format(name, missing))
        else:
            add("warn", "可选增强", "增强未启用：缺 {}（{}）".format(missing, name),
                "核心能力不受影响；想要增强就自行装 {}，⛔ doctor 不代装".format(missing))

    # ⑤ 当前 harness 日志通道
    mirror = os.environ.get("AURORA_LOG_STDOUT", "").strip()
    if mirror in ("0", "false", "off"):
        add("warn", "日志通道", "AURORA_LOG_STDOUT 被关了：GUI harness 里会看不见日志",
            "去掉 AURORA_LOG_STDOUT=0；或改用 `aurora logs --task <id>` 轮询")
    else:
        add("ok", "日志通道", "stdout 镜像开（GUI harness 能看见）；stderr 始终有")

    if as_json:
        print(json.dumps({"checks": checks}, ensure_ascii=False, indent=2))
        return 0 if not any(item["level"] == "error" for item in checks) else EXIT_FAIL

    mark = {"ok": "✓", "warn": "!", "error": "✗"}
    errors = 0
    print("── 天明渡体检（只读：不改配置、不收集凭据）──")
    for item in checks:
        if item["level"] == "error":
            errors += 1
        print("{} {}  {}".format(mark.get(item["level"], "?"), item["name"], item["detail"]))
        if item.get("fix"):
            print("    fix：{}".format(item["fix"]))
    print("\n结论 " + ("PASS" if errors == 0 else "{} 处没接好（按上面的 fix 逐条补）".format(errors)))
    return 0 if errors == 0 else EXIT_FAIL


def _load_one_task(repo, task_id):
    """给新子命令共用：卡集里取一张卡，并确认它已经 init（有 task.json 才谈得上写状态）。"""
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        task = card_from_disk(repo, task_id)  # 并集口径：索引缺卡不等于没这张卡
    if task is None:
        available = [item["id"] for item in tasks]
        raise AuroraError(
            f"task not found: {task_id!r}",
            fix=(f"卡集里现有这些 id：{', '.join(available)}" if available else "卡集是空的，先 init 写卡"),
        )
    directory = task_dir(repo, task_id)
    if not (directory / "task.json").exists():
        raise AuroraError(
            f"task not initialized: {task_id}",
            fix="先 `init --file <你的卡集.json>` 把这张卡铺进 .aurora，再记状态",
        )
    return task, directory


def sources_cli(repo, task_id, advance=None, fail_name=None, as_json=False):
    """来源游标账（2026-11-25 加，E 批）。

    和 `status` 的分工：`status` 回答「这张卡跑到哪」，`sources` 回答「这些来源读到哪」。
    ⛔ 两者不互相替代——游标推进不代表这张卡的状态变了。
    """
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        raise AuroraError(f"task not found: {task_id!r}", fix="先确认卡集里有这张卡")
    directory = task_dir(repo, task_id)
    if not (directory / "task.json").exists():
        raise AuroraError(f"task not initialized: {task_id}", fix="先 `init --file <卡集.json>`")
    if not task.get("sources"):
        raise AuroraError(
            "这张卡没有声明 sources（没有「读到哪」这回事）",
            fix=('卡集里加一段 `"sources": [{"name": "slack-eng", "cursor": null}]`，重跑 init；'
                 '⛔ 别只在 .aurora 的 task.json 里补，卡集才是裁决正本'),
            code=2,
        )
    updated, touched = None, None
    if fail_name:
        handle = filelock.open_locked(directory / ".sources.lock")
        try:
            updated = update_source(task, directory, fail_name, fail=utc_now())
            touched = fail_name
        finally:
            filelock.release(handle)
    elif advance:
        if "=" not in advance:
            raise AuroraError(f"--ok expects NAME=CURSOR, got {advance!r}",
                              fix='例如 `sources --task t1 --ok slack-eng=2026-11-25T00:00:00Z`', code=2)
        name, value = advance.split("=", 1)
        handle = filelock.open_locked(directory / ".sources.lock")
        try:
            updated = update_source(task, directory, name.strip(), cursor=value)
            touched = name.strip()
        finally:
            filelock.release(handle)
    resolved = resolve_sources(task, directory)
    if as_json:
        print(json.dumps({"task_id": task_id, "sources": resolved}, ensure_ascii=False, indent=2))
        return 0
    if updated is not None:
        print(f"{task_id}：来源 {touched} 已记"
              + ("（游标推进，last_fail 清空）" if advance else "（游标不动，只标读不到）"))
    if not resolved:
        print(f"{task_id}：还没有任何游标记录")
        return 0
    section("来源账", "sources")
    print(f"{task_id} 的来源游标（{len(resolved)} 个）：")
    for name in sorted(resolved):
        entry = resolved[name]
        line = f"  {name}  cursor={entry.get('cursor') or '—'}  last_ok={entry.get('last_ok_at') or '—'}"
        if entry.get("last_fail"):
            line += f"  ⚠️ 读不到（{entry['last_fail']}）"
        print(line)
    return 0


def deliver_cli(repo, task_id, status, key, note=None, as_json=False):
    """投递三态记账（2026-11-25 加，E 批）。

    顺序是硬规矩：**先拿到外部确认，再记 confirmed**。
    `maybe`＝请求发出去了但结果不明——此时进度既不前进也不回退，下一轮先按同一个 key 查历史。
    """
    task, directory = _load_one_task(repo, task_id)
    handle = filelock.open_locked(directory / ".sources.lock")
    try:
        record = record_delivery(directory, task_id, status, key, note=note)
    finally:
        filelock.release(handle)
    if as_json:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0
    if record.get("status") == "duplicate":
        print(f"{task_id}／{key}：已经 confirmed 过（{record.get('at')}）——⛔ 不重复记账")
        return 0
    section("信旗", "deliver")
    print(f"{task_id}／{key}：{status}  [{status}]")
    if record.get("effective_status") == "confirmed":
        print("  ⇒ 这个 key 已确认；本次回执已留档")
    elif status == "confirmed":
        print("  ⇒ 可以推进账本与游标了")
    elif status == "maybe":
        print("  ⇒ 进度不回退也不前进；下一轮先按这个 key 查目标处有没有，再决定重发")
    else:
        print("  ⇒ 没发出去：内容留在运行记录里等人处理，游标不动")
    return 0


def cmd_logs(repo, task_id, tail=30, since=None, as_json=False):
    """打印一张卡的航海日志尾巴（1.26.0）。

    **为什么在 CLI 里加这条**：`run` 在 GUI harness（豆包、某些 IDE 的 exec 面板）里是黑盒——
    会话拿到的只是最后一坨回执，中途的航海日志在 stderr 里被丢了。人要看「现在跑到哪」，
    只有轮询这条路：`aurora logs --task X --tail 20`，隔几秒调一次，不比等回执差。
    ⛔ 只读日志、卡面和回执，不改任何状态。
    """
    directory = repo / ".aurora" / "tasks" / task_id
    loop = directory / "loop.log"
    if not directory.is_dir():
        print(f"没有这张卡：{task_id}（看 .aurora/tasks/ 下有什么）", file=sys.stderr)
        return 2
    try:
        task = read_json(directory / "task.json")
    except (OSError, ValueError):
        task = {}
    if not isinstance(task, dict):
        task = {}
    state = task.get("state")
    stage = task.get("stage")
    # 续跑后的卡面可能仍带上一轮 evidence，日志和回执也会保留旧停点。
    stopped_or_unknown = state in ("stuck", None)
    if stopped_or_unknown:
        evidence = task.get("evidence")
        blocking_stage = evidence.get("blocking_stage") if isinstance(evidence, dict) else None
        legacy_embedded = task.get("receipt")
        legacy_stage = legacy_embedded.get("stage") if isinstance(legacy_embedded, dict) else None
        stage = blocking_stage or task.get("blocking_stage") or stage or legacy_stage
        if not stage:
            for path in (directory / "evidence" / "receipt.json", directory / "receipt.json"):
                try:
                    receipt = read_json(path)
                except (OSError, ValueError):
                    continue
                if not isinstance(receipt, dict):
                    continue
                stage = receipt.get("blocking_stage")
                if not stage and receipt.get("reason"):
                    stage = f"{receipt.get('state') or ''}／{receipt['reason']}"
                attempts = receipt.get("attempts")
                if not stage and isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
                    last = attempts[-1]
                    stage = f"attempt {last.get('attempt')} stage={last.get('stage')}"
                if stage:
                    break
    lines = []
    if loop.exists():
        with open(loop, encoding="utf-8") as handle:
            lines = [line.rstrip("\n") for line in handle]
    if stopped_or_unknown and not stage:
        # 最后一道兜底：从原始日志尾部找停点，不随 --since 裁掉。
        # （``STOP attempts exhausted (2/4) blocking=reviews_vote``）。
        for line in reversed(lines[-6:]):
            hit = re.search(r"blocking=([A-Za-z0-9_]+)", line)
            if hit:
                stage = "blocked:" + hit.group(1)
                break
    if since:
        idx = 0
        for i, line in enumerate(lines):
            if line.startswith(since):
                idx = i + 1
        lines = lines[idx:]
    lines = lines[-max(1, tail):]
    if as_json:
        print(json.dumps({"task": task_id, "state": state, "stage": stage,
                          "lines": lines}, ensure_ascii=False, indent=2))
        return 0
    print(f"—— 航海日志 [{task_id}] ——")
    print(f"船位 {state or '未知'} · 阶段 {stage or '—'} · 共 {len(lines)} 行（tail {tail}）")
    for line in lines:
        print(f"  {line}")
    if not lines:
        print("  （还没有日志：这张卡没跑过 run，或 loop.log 被清了）")
    return 0


# ── 航次码账与卡面前置闸（2026-12-01，aurora-guard-p1）────────────────────────
# 两件事，都做成**可机判的闸**，⛔ 不做成「日志里提醒一句」：
#   ① `codes`：一条命令看清全库航次码，撞号／格式异常即 rc=2；`--fix` 只动 pending 未发船的卡。
#   ② `cardcheck`：改卡面前先问一句「这张卡入港了没有」，非 pending 直接 rc=3 并指向 supersede。
# 病灶见 cards/aurora-guard-p1.md：宿主把**已入港**的卡当未竟卡去改卡面（改动只能整件回滚），
# 同时两张卡撞同一个航次码 61128VF 而 `status` 照常显示、没人报错。

CARD_LOCKED_HINT = "已入港，改卡面无效；要改请开 `{task_id}` 同族 supersede 新卡"


def card_locked_message(task_id, state):
    """非 pending 卡的统一话术：`intake` 与 `cardcheck` 复述**同一句**，⛔ 各写一套。

    以前 `intake` 只说「id 已在库（state=committed）」，读起来像「换个 id 就行」，
    于是有人直接去改那张卡的卡面——改完才发现那张卡早就靠岸，改动只能整件回滚。
    """
    # 开头仍留「已在库」四个字：既有用例与人的既有读法都靠它认「这张卡在库里」，
    # 新加的是后面那半句「改卡面无效、走 supersede」。⛔ 不是把旧话术换掉，是补上出路。
    return ("id「{}」已在库（state={}）；{}；具体做法：新开 `{}-p2`（或 `{}-p3`…）"
            "并在新卡 `origin` 里引用旧卡，⛔ 不要改旧卡卡面").format(
                task_id, state, CARD_LOCKED_HINT.format(task_id=task_id), task_id, task_id)


def _codes_rows(repo):
    """扫全库，给每张卡一行：code／task_id／state／是否已 pin／格式是否合法／建卡时间。"""
    tasks_root = Path(repo) / DEFAULT_STORE / "tasks"
    rows = []
    if not tasks_root.exists():
        return rows
    # 先收已 pin 的码当占用表，再给未 pin 的卡算「将会拿到什么号」——顺序不能反，
    # 否则两张未 pin 的卡会算出同一个号，`codes` 自己先撞一次。
    taken = {}
    raw = []
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists():
            continue
        try:
            record = read_json(record_path)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        pinned = str(record.get("voyage_code") or "").strip()
        try:
            st = record_path.stat()
            born = getattr(st, "st_birthtime", None)
            if born is None:
                born = st.st_mtime
        except OSError:
            born = 0.0
        raw.append((directory, record, pinned, born))
        if pinned:
            taken.setdefault(pinned, str(record.get("id") or directory.name))
    for directory, record, pinned, born in raw:
        task_id = str(record.get("id") or directory.name)
        code = pinned or voyage_code(directory, taken=taken)
        if not pinned and code:
            taken.setdefault(code, task_id)
        rows.append({
            "task_id": task_id,
            "code": code,
            "state": record.get("state") or "pending",
            "pinned": bool(pinned),
            "format_ok": voyage_code_format_ok(code) if code else False,
            "born": born,
            "sailed": bool(record.get("current_run")),
            "prev": record.get("voyage_code_prev"),
            "directory": directory,
        })
    return rows


def _codes_conflicts(rows):
    """把行分成「撞号组」与「格式异常」，返回 (by_code, conflicts, bad_format)。"""
    by_code = {}
    for row in rows:
        if not row["code"]:
            continue
        by_code.setdefault(row["code"], []).append(row)
    conflicts = {code: group for code, group in by_code.items() if len(group) > 1}
    bad_format = [row for row in rows if row["code"] and not row["format_ok"]]
    return by_code, conflicts, bad_format


def _fresh_voyage_code(directory, taken):
    """按本卡建卡时间重算一枚**没被占用**的号（`codes --fix` 用；⛔ 不看旧号）。"""
    path = Path(directory) / "task.json"
    try:
        st = path.stat()
        born = getattr(st, "st_birthtime", None)
        if born is None:
            born = st.st_mtime
        dt = datetime.fromtimestamp(born)
    except OSError:
        return None
    prefix = _voyage_prefix(dt)
    for idx in range(26 * 27):
        code = prefix + _voyage_seq(idx)
        if code not in taken:
            return code
    return None


def _codes_fix(repo, rows):
    """只重排「state=pending 且未发船」的撞号／格式异常卡；其余一律打印「历史码不改」。

    ⛔ 这是本卡的红线：已入港卡（committed／cancelled／任何跑过的卡）的号**一个字都不动**。
    重排留痕写 `voyage_code_prev`，事后能答「这号原来是什么、什么时候改的」。
    """
    _by_code, conflicts, bad_format = _codes_conflicts(rows)
    # 谁留谁走：同一组里建卡最早的那张留（号本来就是先给它的），其余 pending 未发船的走；
    # 非 pending 的一律留并打印「历史码不改」。未 pin 的卡不参与——它 pin 时会自己绕开。
    movers = []
    for code, group in sorted(conflicts.items()):
        ordered = sorted(group, key=lambda row: (row["born"], row["task_id"]))
        # 先给「已入港」的每一张都留一句话：⛔ 不因为它是这一组里最早的就默默不动。
        for row in ordered:
            if row["pinned"] and (row["state"] != "pending" or row["sailed"]):
                print("历史码不改  {}  {}（state={}{}）".format(
                    code, row["task_id"], row["state"],
                    "，已发船" if row["sailed"] else ""))
        # 留号的那张：**已入港的卡优先**——它那个号是历史码，谁都动不了，pending 卡必须让开。
        # 本组全是 pending 时，留建卡最早的那张（号本来就是先给它的）。
        keeper = next((row for row in ordered
                       if row["pinned"] and (row["state"] != "pending" or row["sailed"])),
                      None) or next((row for row in ordered if row["pinned"]), None)
        for row in ordered:
            if row is keeper or not row["pinned"]:
                continue
            if row["state"] != "pending" or row["sailed"]:
                continue
            movers.append((row, code))
    for row in bad_format:
        if not row["pinned"]:
            continue
        if row["state"] != "pending" or row["sailed"]:
            print("历史码不改  {}  {}（state={}{}，格式异常但已入港）".format(
                row["code"], row["task_id"], row["state"],
                "，已发船" if row["sailed"] else ""))
            continue
        if any(row["task_id"] == item["task_id"] for item, _c in movers):
            continue
        movers.append((row, row["code"]))

    if not movers:
        print("没有可重排的卡（撞号／格式异常若都在已入港卡上，只能人工确认后另开工单）")
        return 0

    moved_ids = {row["task_id"] for row, _code in movers}
    taken = {row["code"] for row in rows if row["code"] and row["task_id"] not in moved_ids}
    changed = 0
    for row, old_code in movers:
        task_id = row["task_id"]
        new_code = _fresh_voyage_code(row["directory"], taken)
        if not new_code:
            print("重排失败  {}  {}：同小时桶已满（⛔ 不硬塞）".format(old_code, task_id),
                  file=sys.stderr)
            continue
        record_path = row["directory"] / "task.json"
        try:
            record = read_json(record_path)
        except (OSError, ValueError) as exc:
            print("重排失败  {}  {}：读不出卡（{}）".format(old_code, task_id, exc), file=sys.stderr)
            continue
        record["voyage_code_prev"] = old_code
        record["voyage_code"] = new_code
        write_json(record_path, record)
        taken.add(new_code)
        changed += 1
        print("重排  {} → {}  {}（voyage_code_prev={}）".format(old_code, new_code, task_id, old_code))
    # 已入港卡占着号、pending 卡让开了，冲突仍可能在 ⇒ 明说，⛔ 不假装修完。
    print("重排 {} 张".format(changed))
    return changed


def cmd_codes(repo, as_json=False, fix=False):
    """`codes`：一条命令看清全库航次码，撞号／格式异常即 rc=2。

    为什么要它：`status` 逐卡显示航次号，两张卡同号时**看起来一切正常**——没人会去
    逐行比对 40 个六位码。撞号是「编号」问题，就该有一条只回答编号的命令。
    """
    rows = _codes_rows(repo)
    if fix:
        _codes_fix(repo, rows)
        rows = _codes_rows(repo)   # 修完复扫：读数以盘上为准，⛔ 不拿内存里的结果冒充
    _by_code, conflicts, bad_format = _codes_conflicts(rows)
    if as_json:
        payload = {
            "tasks": [
                {
                    "code": row["code"],
                    "task_id": row["task_id"],
                    "state": row["state"],
                    "pinned": row["pinned"],
                    "format_ok": row["format_ok"],
                    "conflict_with": sorted(
                        other["task_id"] for other in _by_code.get(row["code"], [])
                        if other["task_id"] != row["task_id"]) if row["code"] in conflicts else [],
                    "voyage_code_prev": row["prev"],
                }
                for row in rows
            ],
            "conflicts": len(conflicts),
            "format_errors": len(bad_format),
            "ok": not conflicts and not bad_format,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["ok"] else EXIT_FAIL
    print("── 航次码账（codes）──")
    if not rows:
        print("还没有任何卡（.aurora/tasks/ 是空的）")
        return 0
    for row in sorted(rows, key=lambda item: (item["code"] or "~", item["task_id"])):
        code = row["code"] or "（无号）"
        line = "  {:<9} {:<40} {}".format(code, row["task_id"], row["state"])
        marks = []
        if row["code"] in conflicts:
            others = sorted(other["task_id"] for other in conflicts[row["code"]]
                            if other["task_id"] != row["task_id"])
            marks.append("✗ 撞号（与 {} 同号）".format("、".join(others)))
        if row["code"] and not row["format_ok"]:
            marks.append("✗ 格式异常")
        if not row["pinned"]:
            marks.append("· 未固定（上面是将会分配的号）")
        if row["prev"]:
            marks.append("· 曾用号 {}".format(row["prev"]))
        if marks:
            line += "  " + "  ".join(marks)
        print(line)
    print("共 {} 张卡 · 撞号 {} 组 · 格式异常 {} 张".format(len(rows), len(conflicts), len(bad_format)))
    if conflicts or bad_format:
        print("⇒ 撞号／格式异常一律 rc=2。可重排的只有 pending 未发船的卡："
              "`aurora codes --fix`（已入港卡的历史码一个字都不动）")
        return EXIT_FAIL
    print("⇒ 航次码全库唯一，格式合法（rc=0）")
    return 0


def cmd_cardcheck(repo, paths, as_json=False):
    """`cardcheck`：改卡面前的前置闸——这张卡入港了没有？

    退出码（可机判，⛔ 不是「打印一句提醒」）：
      0  pending：可以改
      3  已入港（committed／cancelled 等非 pending）：⛔ 改卡面无效，指向 supersede
      4  卡面本身不成立（缺 id／JSON 读不出）或库里根本没有这张卡
    """
    results = []
    worst = 0
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute():
            # 相对路径先按**当前目录**解（人就在 cards/ 边上敲命令），那儿没有才按库根解。
            # ⛔ 不静默落到一个不存在的路径上：两条都试过还是没有，就照实报「读不出卡面」。
            here = Path.cwd() / path
            path = here if here.exists() else Path(repo) / path
        entry = {"path": str(path), "task_id": None, "state": None, "verdict": None, "message": ""}
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            entry.update(verdict="unreadable", message="读不出卡面：{}".format(exc))
            results.append(entry)
            worst = max(worst, EXIT_PREFLIGHT)
            continue
        try:
            card, _note = _card_from_text(text, str(path))
        except ValueError as exc:
            entry.update(verdict="invalid_card", message=str(exc))
            results.append(entry)
            worst = max(worst, EXIT_PREFLIGHT)
            continue
        task_id = str(card.get("id") or "").strip()
        if not task_id:
            entry.update(verdict="missing_id", message="卡面缺 id：先补 id 再谈改不改")
            results.append(entry)
            worst = max(worst, EXIT_PREFLIGHT)
            continue
        entry["task_id"] = task_id
        record_path = Path(repo) / DEFAULT_STORE / "tasks" / task_id / "task.json"
        if not record_path.exists():
            entry.update(verdict="not_in_library", state=None,
                         message="库里没有 `{}`：这是新卡，走 `aurora intake --file {}` 收进来"
                                 .format(task_id, path.name))
            results.append(entry)
            worst = max(worst, EXIT_PREFLIGHT)
            continue
        state = state_of(repo, task_id)
        entry["state"] = state
        if state == "pending":
            entry.update(verdict="pending", message="pending：卡面可改（改完记得 `intake --force` 重收）")
        else:
            entry.update(verdict="locked", message=card_locked_message(task_id, state))
            worst = max(worst, EXIT_NEEDS_HUMAN)
        results.append(entry)
    if as_json:
        print(json.dumps({"cards": results, "exit": worst}, ensure_ascii=False, indent=2))
        return worst
    for entry in results:
        head = entry["task_id"] or entry["path"]
        print("卡面  {}".format(head))
        print("  文件  {}".format(entry["path"]))
        if entry["state"]:
            print("  状态  {}".format(entry["state"]))
        print("  判定  {}".format(entry["message"]))
    if worst == EXIT_NEEDS_HUMAN:
        print("⇒ rc=3：有卡已入港，改卡面无效（改动走 supersede 新卡）")
    elif worst == EXIT_PREFLIGHT:
        print("⇒ rc=4：卡面本身不成立或库里没有这张卡（先修卡面／先收卡）")
    else:
        print("⇒ rc=0：都是 pending，可以改")
    return worst


def build_parser():
    parser = argparse.ArgumentParser(description="Aurora crossing controlled engineering loop")
    parser.add_argument("--repo", default=None,
                        help="repository root（缺省：从当前目录向上找已有 .aurora；找不到才在当前目录建）")
    parser.add_argument("--json", action="store_true",
                        help="机器可读输出（给脚本/CI 用）；默认是人读摘要")
    parser.add_argument("--quiet", action="store_true",
                        help="关掉实时航海日志（默认打到 stderr，每行一条；--json 时自动关）；"
                             "`status` 下还收窄成首屏：1 行状态 + ≤3 个下一步选项，细节进 .aurora/FIRST_RUN.md")
    parser.add_argument("--log-stdout", action="store_true",
                        help="航海日志同时打到 stdout（GUI harness／只收 stdout 的会话用；**1.26.2 起默认就是开的**，"
                             "这条只为兼容旧脚本；关它用 --no-log-stdout 或 AURORA_LOG_STDOUT=0。--json 时无效）")
    parser.add_argument("--no-log-stdout", action="store_true",
                        help="只打 stderr、不镜像到 stdout（要拿 stdout 单独 grep／管道时用）")
    parser.add_argument("--version", action="version", version=f"Aurora {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    init_parser = sub.add_parser("init")
    init_parser.add_argument("--file", required=True)
    init_parser.add_argument("--force", action="store_true",
                             help="已在库的卡也重铺（⛔ 仅限 pending：跑过、签过字的卡不重置）")
    intake_parser = sub.add_parser("intake", help="收一张航卡入库（一张一个文件，校验通过才进库）")
    intake_parser.add_argument("--file", action="append", default=None,
                               help="航卡文件（可重复给多次）：Markdown 里带 ```json 围栏，或纯 JSON")
    intake_parser.add_argument("--dir", default=None,
                               help="收一个目录下的全部 .md／.json（默认 cards/inbox）")
    intake_parser.add_argument("--force", action="store_true",
                               help="id 已存在且状态仍是 pending 时才替换（⛔ 不会覆盖跑过或已签字的卡）")
    intake_parser.add_argument("--dry-run", dest="intake_dry", action="store_true",
                               help="只看收不收，不写库")
    intake_parser.add_argument("--no-chain", dest="no_chain", action="store_true",
                               help="不收技能连锁（⛔ 默认会给卡挂一段建议位 skills）")
    preflight_parser = sub.add_parser("preflight", help="发船前的批次预检（只读：不改状态、不发船）")
    preflight_parser.add_argument("--tasks", default=None, help="逗号分隔；缺省=全部 pending")
    preflight_parser.add_argument("--json", dest="preflight_json", action="store_true",
                                  help="（预留）当前总是人读摘要")
    preflight_parser.add_argument("--skills-mode", default=None, choices=("scan", "manifest", "off"),
                                  help="连锁索引怎么来：扫本地库／只认发布包清单／不挂")
    skills_parser = sub.add_parser("skills", help="技能连锁索引：扫库、出清单、给一张卡试算")
    skills_parser.add_argument("--root", default=None, help="技能库根目录（默认本技能所在库）")
    skills_parser.add_argument("--build", action="store_true", help="扫库并写 chain.manifest.json")
    skills_parser.add_argument("--extra", default=None, help="额外条目 JSON（CLI 类），与扫到的合并")
    skills_parser.add_argument("--list", dest="skills_list", action="store_true", help="列出索引")
    sub.add_parser("dry-run")
    doctor_parser = sub.add_parser("doctor", help="只读体检：四席可用性／路径可写／演示卡／日志通道")
    doctor_parser.add_argument("--json", dest="json_sub", action="store_true")
    patrol_parser = sub.add_parser("patrol", help="内置轻巡狩：资源／进程／航道占位；默认只读")
    patrol_parser.add_argument("--json", dest="json_sub", action="store_true")
    patrol_parser.add_argument("--execute", action="store_true",
                               help="安全拓宽：清死占位、回收终态干净 worktree、唤醒依赖；不杀进程")
    board_parser = sub.add_parser("board", help="全员号令板：看消息／发协调消息（不产生裁决）")
    board_parser.add_argument("--task", default=None)
    board_parser.add_argument("--json", dest="json_sub", action="store_true")
    board_parser.add_argument("--post", default=None, help="协调摘要；须同时给 --kind 与 --to")
    board_parser.add_argument("--kind", default="blocked", choices=["blocked", "interface_declared", "resource_request", "review_returned"])
    board_parser.add_argument("--to", action="append", default=None, help="接收者 task id／@all，可重复")
    board_parser.add_argument("--wait-key", default=None)
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--task", default=None,
                               help="不给就列出所有卡的一行摘要")
    status_parser.add_argument("--json", dest="json_sub", action="store_true",
                               help="吐原始 task.json（给脚本/CI 用）；默认是人读摘要")
    status_parser.add_argument("--stale-days", type=float, default=7,
                               help="ready_to_commit／stuck 超过多少天就给「陈旧」提示（默认 7，0 关掉）")
    status_parser.add_argument("--portable", action="store_true",
                               help="只查可移植性：卡里有没有绝对路径（换机器／换 agent 前跑一次）")
    status_parser.add_argument("--voice", choices=["nautical", "plain"], default=None,
                               help="摘要下面的语气块：nautical（默认，航海日志）／plain（关掉）")
    status_parser.add_argument("--plain", dest="voice_plain", action="store_true",
                               help="等价于 --voice plain")
    brief_parser = sub.add_parser(
        "brief", help="执航号入口：船号/航次号（如 61128VF／荣新号）→ 卡的上下文简报。"
                      "给任何会话（含非宿主）快速接上执航上下文")
    brief_parser.add_argument("--ref", required=True,
                              help="航次号／船号／卡 id，可混写（如 \"61128VF\" 或 \"荣新号 61129AB\"）")
    brief_parser.add_argument("--json", dest="json_sub", action="store_true",
                              help="吐原始 task.json；默认是人读简报")
    codes_parser = sub.add_parser(
        "codes", help="航次码账：列 code／task_id／state，撞号或格式异常即 rc=2（--fix 只重排 pending 未发船的卡）")
    codes_parser.add_argument("--json", dest="json_sub", action="store_true",
                              help="机器可读输出（给脚本/CI 用）")
    codes_parser.add_argument("--fix", action="store_true",
                              help="重排撞号／格式异常的 pending 未发船卡（写 voyage_code_prev 留痕）；"
                                   "⛔ 已入港卡的历史码一个字都不动")
    cardcheck_parser = sub.add_parser(
        "cardcheck", help="改卡面前的前置闸：这张卡入港了没有（非 pending 退 3 并指向 supersede）")
    cardcheck_parser.add_argument("--path", action="append", default=None, required=True,
                                  help="卡面文件（cards/**.md，可重复给多次）")
    cardcheck_parser.add_argument("--json", dest="json_sub", action="store_true",
                                  help="机器可读输出（给脚本/CI 用）")
    logs_parser = sub.add_parser("logs", help="看一张卡的航海日志尾巴（GUI harness 里 run 是黑盒，用它轮询）")
    logs_parser.add_argument("--task", required=True)
    logs_parser.add_argument("--tail", type=int, default=30, help="最后多少行（默认 30）")
    logs_parser.add_argument("--since", default=None,
                             help="只给这一行之后的（传 loop.log 里已看过的最后一条时间戳前缀，如 2026-11-26T01:4）")
    logs_parser.add_argument("--json", dest="json_sub", action="store_true",
                             help="连 state／stage 一起吐 JSON（给轮询脚本用）")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--task", required=True)
    run_parser.add_argument("--cost", default=None, help="known cost spent before this run; omit when unknown")
    run_parser.add_argument("--resume", action="store_true",
                            help="从 stuck 继续，复用原 worktree（⛔ 不要用 init 重跑）")
    run_parser.add_argument("--rework", action="store_true",
                            help="强制丢弃旧 worktree 重来（标准改过时 --resume 会自动这么做，"
                                 "只有标准没变但你想重来时需显式加）")
    run_parser.add_argument("--json", dest="json_sub", action="store_true",
                            help="机器可读输出（给脚本/CI 用）；默认是人读摘要")
    run_parser.add_argument("--detach", action="store_true",
                            help="独立会话发船并启监视器；外层调用超时不会带走引擎")
    run_parser.add_argument("--no-view", action="store_true",
                            help="本次不自动打开只读航海日志 GUI（等价于 AURORA_VIEW=0）")
    watch_parser = sub.add_parser("watch", help="跟踪状态／停滞／引擎中断；--follow 可持续输出事件")
    watch_parser.add_argument("--task", required=True)
    watch_parser.add_argument("--pid", type=int, default=None, help="要监视的独立引擎 PID")
    watch_parser.add_argument("--follow", action="store_true", help="前台持续输出，直到终态")
    watch_parser.add_argument("--interval", type=float, default=5.0, help="轮询间隔秒数（默认 5）")
    wait_parser = sub.add_parser(
        "wait", help="阻塞到一张卡到终态（只读：不 build／不 run／不写状态）")
    wait_parser.add_argument("--task", required=True)
    wait_parser.add_argument("--timeout", type=float, default=3600.0,
                             help="最长等多少秒（默认 3600）；超时退 4 并打当前状态")
    wait_parser.add_argument("--interval", type=float, default=5.0,
                             help="轮询间隔秒数（默认 5，下限 1；⛔ 不忙等）")
    wait_parser.add_argument("--json", dest="json_sub", action="store_true",
                             help="机器可读输出（给脚本／CI 用）")
    inbox_parser = sub.add_parser(
        "inbox", help="取件口：列未读取件单；--read 清读（只读写 .aurora/inbox/）")
    inbox_parser.add_argument("--read", action="store_true", help="把取件单标为已读")
    inbox_parser.add_argument("--task", default=None, help="配合 --read：只清这一张")
    inbox_parser.add_argument("--json", dest="json_sub", action="store_true",
                              help="机器可读输出（给脚本／CI 用）")
    view_parser = sub.add_parser("view", help="启动／复用常驻只读航海日志 GUI（启动器退出后页面继续存活）")
    view_parser.add_argument("--task", default=None, help="启动后选中这张卡")
    view_parser.add_argument("--port", type=int, default=None,
                             help="显式端口；缺省固定 8870（也可用 AURORA_VIEW_PORT）")
    view_parser.add_argument("--host", default=None,
                             help="监听地址；缺省 0.0.0.0（也可用 AURORA_VIEW_HOST）")
    view_parser.add_argument("--no-browser", action="store_true", help="只启动／打印地址，不弹浏览器")
    view_parser.add_argument("--stop", action="store_true",
                             help="关闭匹配的查看器；默认按 --repo，配 --port 只关该口")
    reply_parser = sub.add_parser("reply")
    reply_parser.add_argument("--task", required=True)
    reply_parser.add_argument("--text", required=True, help="人对这张卡的答复（park 之后续跑时注入 $AURORA_REPLY）")
    reply_parser.add_argument("--from", dest="sender", default="human")
    diff_parser = sub.add_parser("diff", help="看一张卡改了什么（commit 前用）")
    diff_parser.add_argument("--task", required=True)
    diff_parser.add_argument("--patch", action="store_true",
                             help="给完整 diff；默认只给每个文件的增删行数")
    commit_parser = sub.add_parser("commit")
    commit_parser.add_argument("--task", required=True)
    commit_parser.add_argument("--yes", action="store_true")
    commit_parser.add_argument("-m", "--message", default=None,
                               help="提交正文（缺省 `aurora: <卡名>`）；走 -F 落文件，反引号与换行不会被 shell 吃")
    commit_parser.add_argument("--no-land", dest="no_land", action="store_true",
                               help="只提交、不接入正本（默认提交后就地 cherry-pick 进正本当前分支）")
    ac_parser = sub.add_parser("autocommit",
                               help="低风险卡的自动签字提交并接入正本（须 auto_commit:true＋risk:low；无 push）")
    ac_parser.add_argument("--task", required=True)
    ac_parser.add_argument("-m", "--message", default=None, help="提交正文")
    ac_parser.add_argument("--no-land", dest="no_land", action="store_true",
                           help="只提交、不接入正本")
    land_parser = sub.add_parser(
        "land", help="把一张已提交的卡接入正本（cherry-pick 分支独有提交；冲突不硬来）")
    land_parser.add_argument("--task", required=True)
    land_parser.add_argument("--json", action="store_true")
    clean_parser = sub.add_parser("clean")
    clean_parser.add_argument("--task", default=None,
                              help="收这一张；不给 --task 时须给 --all-clean 或 --orphans")
    clean_parser.add_argument(
        "--force", action="store_true",
        help="worktree 有未提交改动时仍要回收（须在交互终端里输入 yes 确认）")
    clean_parser.add_argument("--all-clean", dest="all_clean", action="store_true",
                              help="批量：逐条走脏保护，干净的收、脏的跳过（默认干跑）")
    clean_parser.add_argument("--dry-run", dest="clean_dry", action="store_true",
                              help="只列不动盘（--all-clean 默认就是干跑，这条是显式写法）")
    clean_parser.add_argument("--yes", action="store_true",
                              help="--all-clean 真收的开关（仍需交互终端）")
    clean_parser.add_argument("--orphans", action="store_true",
                              help="列「登记在册但路径不存在」的 worktree（只读第一步）")
    clean_parser.add_argument("--prune", action="store_true",
                              help="配合 --orphans：确认后真 prune（⛔ 不会清路径仍存在的条目）")
    hold_parser = sub.add_parser("hold", help="临时停航：整族卡或单卡暂停发船（⛔ 不动 state）")
    hold_parser.add_argument("--skill", dest="scope_skill", default=None,
                             help="停这一族：skills/<名>（如 天明渡Aurora）")
    hold_parser.add_argument("--scope", default=None, help="直接给作用域：skill:<名>／task:<id>")
    hold_parser.add_argument("--task", default=None, help="只停这一张卡")
    hold_parser.add_argument("--reason", default="", help="为什么停、等什么再开")
    hold_parser.add_argument("--until-hours", dest="until_hours", type=float, default=None,
                             help="到点自动解禁（小时）；不给就一直停到人撤")
    hold_parser.add_argument("--release", action="store_true", help="撤掉这条停航")
    hold_parser.add_argument("--list", dest="list_only", action="store_true", help="看停航簿")
    sources_parser = sub.add_parser("sources", help="看／记来源游标（读到哪，不是跑到哪）")
    sources_parser.add_argument("--task", required=True)
    sources_parser.add_argument("--ok", default=None, metavar="NAME=CURSOR",
                                help="推进某个来源的游标（同时清掉 last_fail）")
    sources_parser.add_argument("--fail", dest="fail_name", default=None, metavar="NAME",
                                help="标某个来源这一轮读不到（⛔ 游标不动）")
    sources_parser.add_argument("--json", dest="json_sub", action="store_true")
    deliver_parser = sub.add_parser("deliver", help="记一条投递结果（confirmed／maybe／not_sent）")
    deliver_parser.add_argument("--task", required=True)
    deliver_parser.add_argument("--status", required=True, choices=list(DELIVERY_STATUSES))
    deliver_parser.add_argument("--key", required=True, help="幂等键（标题／消息号／文件名）")
    deliver_parser.add_argument("--note", default=None)
    deliver_parser.add_argument("--json", dest="json_sub", action="store_true")
    atmos_parser = sub.add_parser("atmosphere", help="日志纸：看开放式提示词／写一句彩蛋／撤一句")
    atmos_parser.add_argument("--task", required=True)
    atmos_parser.add_argument("--lang", choices=["zh", "en"], default="zh",
                              help="zh＝中文（默认）；en＝英文，地名走威妥玛式（Wenchow／Chekiang）")
    atmos_parser.add_argument("--slot", choices=["flavor", "anomaly", "place", "star", "light", "hail_echo"],
                              default="flavor",
                              help="flavor＝风物（默认）；anomaly＝异象；place＝船位；star＝星位；light＝天光；"
                                   "hail_echo＝呼号回声（显示层附言，⛔ 呼号真值由状态机出、不可写）")
    atmos_parser.add_argument("--set", dest="set_text", default=None, help="写入的那一句（会过校验）")
    atmos_parser.add_argument("--clear", action="store_true", help="撤掉本卡这一槽的现场写作，回落固定池")
    atmos_parser.add_argument("--print-prompt", dest="prompt_only", action="store_true",
                              help="只打印提示词")
    atmos_parser.add_argument("--json", dest="json_sub", action="store_true")
    crew_parser = sub.add_parser("crew", help="船员：选角／看配置／探活（角色偏好存在 .aurora/crew.json）")
    crew_parser.add_argument("action", nargs="?", default="show",
                             choices=["show", "assign", "probe", "landing", "reset", "models"],
                             help="show＝看配置（默认）；assign＝选角；probe＝探活；"
                                  "landing＝GUI 席落档复核（核 --file 里的 __AUR_LANDING__ 行）；reset＝清空重选")
    crew_parser.add_argument("--sailor", default=None, help="水手：首轮实现命令")
    crew_parser.add_argument("--fix", dest="sailor_fix", default=None, help="水手：失败后修复命令")
    crew_parser.add_argument("--captain", default=None, help="船长：唯一有通过权的评审命令")
    crew_parser.add_argument("--mate", default=None, help="大副：分歧时第二眼（无通过权）")
    crew_parser.add_argument("--second-mate", dest="second_mate", default=None, help="二副（无通过权）")
    crew_parser.add_argument("--sailor-model", dest="sailor_model", default=None,
                             help='水手模型二元组，JSON：{"provider":"...","model":"..."}')
    crew_parser.add_argument("--captain-model", dest="captain_model", default=None,
                             help='船长模型二元组，JSON')
    # 2026-11-25 补：大副/二副也要能声明模型，否则深度探活对它们只能验到可执行文件，
    # 又回到「进程在就算活」的假阳性（本地AI通道 45 号档）。
    crew_parser.add_argument("--mate-model", dest="mate_model", default=None,
                             help='大副模型二元组，JSON')
    crew_parser.add_argument("--second-mate-model", dest="second_mate_model", default=None,
                             help='二副模型二元组，JSON')
    # 随口说一句（2026-11-25 加）：用户不必记 provider/model 全名，也不必拼命令。
    # 例：`aurora crew assign --say "船长用 gemini" --say "大副随便"`。
    # 解析器（crew_resolve）把「称呼」翻成候选，真落档仍靠探活回执——⛔ 不靠名字猜。
    crew_parser.add_argument("--say", dest="say", action="append", default=None,
                             help='随口说：如 "船长用 gemini"、"大副随便"、"水手 deepseek flash"（可多次）')
    crew_parser.add_argument("--dry-run", dest="crew_dry_run", action="store_true",
                             help="只把「我读成了什么」摆出来，不落盘、不探活")
    crew_parser.add_argument("--role", default=None,
                             help="crew models 用：按哪个角色给推荐（sailor／captain／mate／second_mate）")
    # crew landing 用（2026-11-27 补：探活理由里一直让跑这条，子命令却不存在）
    crew_parser.add_argument("--file", dest="landing_file", default=None,
                             help="crew landing：宿主读回的文本文件（末行 __AUR_LANDING__{...}）")
    crew_parser.add_argument("--text", dest="landing_text", default=None,
                             help="crew landing：直接把读回文本传进来（省一个文件）")
    crew_parser.add_argument("--json", dest="json_sub", action="store_true")
    forks_parser = sub.add_parser("forks", help="有限二叉树：口径未定时两臂都做，默认臂继续，最后整棵树交给用户挑")
    forks_parser.add_argument("action", nargs="?", default="status",
                              choices=["plan", "split", "set", "list", "status", "choose", "close",
                                       "advise", "predict", "audit"],
                              help="plan 开树／split 分叉／set 记一臂结果／status 看树／choose 定臂／close 收束")
    forks_parser.add_argument("--task", default=None, help="这张卡")
    forks_parser.add_argument("--slug", default=None, help="树的短名（plan 用，如 comment-wording）")
    forks_parser.add_argument("--fork", dest="fork_id", default=None, help="树 id（缺省＝唯一那棵）")
    forks_parser.add_argument("--question", default=None, help="要拍的口径问题（plan 用）")
    forks_parser.add_argument("--node", default=None, help="节点 id（split／set 用；根是 R）")
    forks_parser.add_argument("--a", default=None, help="第一臂的名字")
    forks_parser.add_argument("--b", default=None, help="第二臂的名字")
    forks_parser.add_argument("--state", default="gates_pass",
                              help="一臂结果：gates_pass／gates_warn／gates_fail／infeasible／pending")
    forks_parser.add_argument("--note", default="", help="一句话记这臂卡在哪／好在哪")
    forks_parser.add_argument("--cost", type=float, default=0.0, help="这臂花了多少（平台计数）")
    forks_parser.add_argument("--attempts", type=int, default=None, help="这臂试了几轮（默认记满）")
    forks_parser.add_argument("--arm", default=None, help="choose：定哪一臂（不给＝挑默认臂）")
    forks_parser.add_argument("--reason", default="", help="理由（改判决必填）")
    forks_parser.add_argument("--redo", action="store_true", help="改判（须带 --reason，⛔ 不静默覆盖）")
    forks_parser.add_argument("--ta", default="", help="第一臂的标签，逗号分隔（如 贴口径,最小改动）")
    forks_parser.add_argument("--tb", default="", help="第二臂的标签")
    forks_parser.add_argument("--p", type=float, default=None, help="advise：单臂选错的概率（缺省取历史改判率）")
    forks_parser.add_argument("--cost-arm", type=float, default=1.0, help="advise：单臂成本（同一单位）")
    forks_parser.add_argument("--rework", type=float, default=None,
                              help="advise：选错后返工＝几倍单臂成本；不给＝按 2.0 假定，输出会标明「假定」而非实测")
    forks_parser.add_argument("--book", type=float, default=0.15, help="advise：分叉簿记成本（倍单臂）")
    forks_parser.add_argument("--budget", type=float, default=None, help="advise：这次能花的预算")
    forks_parser.add_argument("--caught", dest="caught", action="store_true",
                              help="advise：这个错能被闸当场抓住（返工便宜，通常不值得分）")
    forks_parser.add_argument("--json", dest="json_sub", action="store_true")
    improve_parser = sub.add_parser(
        "improve", help="受控递归改进账本：观察→复现→提案→人工批准→影子→金丝雀→采纳／回退")
    improve_parser.add_argument(
        "action", choices=["observe", "reproduce", "propose", "approve", "implement",
                           "shadow", "canary", "adopt", "reject", "revert", "list", "show", "verify"])
    improve_parser.add_argument("--id", dest="improvement_id", default=None, help="改进候选 id")
    improve_parser.add_argument("--actor", default=None, help="事件行动者；approve／adopt 固定为 host")
    improve_parser.add_argument("--payload", default=None, help="事件 payload JSON 文件（≤1 MiB）")
    improve_parser.add_argument("--state", default=None, choices=list(improvement.STATES),
                                help="list：按状态过滤")
    improve_parser.add_argument("--target-layer", default=None,
                                choices=sorted(improvement.TARGET_LAYERS),
                                help="list：按目标层过滤")
    improve_parser.add_argument("--json", dest="json_sub", action="store_true")
    approve_parser = sub.add_parser("approve", help="批一次动作（一次性凭证，不改卡）")
    approve_parser.add_argument("--task", required=True)
    approve_parser.add_argument("--command", dest="action", required=True,
                                help="要批的完整命令（一字之差就是另一件事）")
    approve_parser.add_argument("--paths", default="", help="涉及的路径，逗号分隔")
    approve_parser.add_argument("--ttl", type=int, default=900, help="凭证有效秒数（默认 900）")
    sub.add_parser("selftest")
    for verb in PASSTHROUGH:
        sub.add_parser(verb, add_help=False)  # 选项与 --help 都留给子脚本。
    return parser


# 主解析器只识别这些命令的位置，具体参数由各脚本解析。
PASSTHROUGH = {"setup": "setup.py", "meter": "aurora_meter.py",
               "verify-lite": "check_lite.py", "verify-skill": "check_skill.py"}


def passthrough(script_name, repo, rest):
    script = SKILL_ROOT / "scripts" / script_name
    if not script.exists():
        print(f"{script_name} missing", file=sys.stderr)
        return 2
    argv = list(rest)
    if not any(arg == "--repo" or arg.startswith("--repo=") for arg in argv):
        argv = ["--repo", str(repo)] + argv
    return subprocess.run([sys.executable, str(script), *argv], check=False).returncode


def cmd_improve(repo: Path, args) -> int:
    action = args.action
    as_json = bool(getattr(args, "json", False))
    if action == "list":
        rows = improvement.list_candidates(
            root=repo, state=args.state, target_layer=args.target_layer)
        if as_json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        elif not rows:
            print("没有改进候选")
        else:
            for row in rows:
                print("{}\t{}\t{}\t{}".format(
                    row["improvement_id"], row["state"], row["target_layer"], row["title"]))
        return 0
    if action == "verify":
        report = improvement.replay_verify(root=repo)
        if as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif report["ok"]:
            print("改进账本校验通过：{} 个事件，{} 个候选".format(
                report["event_count"], report["candidate_count"]))
        else:
            print("改进账本校验失败：{}".format(report.get("error", "unknown")), file=sys.stderr)
        return 0 if report["ok"] else 1
    if not args.improvement_id:
        raise improvement.ImprovementError("缺 --id：改进候选必须有稳定身份")
    if action == "show":
        candidate = improvement.get(args.improvement_id, root=repo)
        if candidate is None:
            raise improvement.ImprovementError("unknown improvement_id: %s" % args.improvement_id)
        if as_json:
            print(json.dumps(candidate, ensure_ascii=False, indent=2))
        else:
            print("{}\t{}\t{}\t{}".format(
                candidate["improvement_id"], candidate["state"],
                candidate["target_layer"], candidate["title"]))
        return 0
    if not args.payload:
        raise improvement.ImprovementError("缺 --payload：该动作需要事件 payload JSON 文件")
    payload = improvement.load_payload(args.payload)
    event_type = "start_implementation" if action == "implement" else action
    actor = args.actor
    candidate = None
    if action == "observe":
        proposer = payload.get("proposer")
        if not isinstance(proposer, str) or not proposer.strip():
            raise improvement.ImprovementError("observe payload 必须包含 proposer")
        if actor and actor != proposer:
            raise improvement.ImprovementError("observe actor 必须等于 proposer")
        actor = proposer
    elif action == "approve":
        if actor != "host":
            raise improvement.ImprovementError("approve 必须显式由 --actor host 发起")
        if set(payload) != {"host_signature_ref", "approved_by"}:
            raise improvement.ImprovementError("approve payload 必须且只能包含 host_signature_ref 与 approved_by")
        if payload["approved_by"] != "host":
            raise improvement.ImprovementError("approve payload 的 approved_by 必须是 host")
        candidate = improvement.approve(
            args.improvement_id, payload["host_signature_ref"], "host", root=repo)
    elif action == "adopt":
        if actor != "host":
            raise improvement.ImprovementError("adopt 必须显式由 --actor host 发起")
        required = {"result", "evidence", "host_signature_ref", "approved_by"}
        optional = {"release_policy_version", "external_patch_ref"}
        if not required.issubset(payload) or set(payload) - required - optional:
            raise improvement.ImprovementError(
                "adopt payload 必须包含 result／evidence／host_signature_ref／approved_by，"
                "且只能附带 release_policy_version／external_patch_ref")
        if payload["approved_by"] != "host":
            raise improvement.ImprovementError("adopt payload 的 approved_by 必须是 host")
        candidate = improvement.adopt(
            args.improvement_id,
            payload["result"],
            payload["evidence"],
            "host",
            root=repo,
            host_signature_ref=payload["host_signature_ref"],
            release_policy_version=payload.get("release_policy_version"),
            external_patch_ref=payload.get("external_patch_ref"),
        )
    elif not actor:
        raise improvement.ImprovementError("该动作需要 --actor")
    if candidate is None:
        candidate = improvement.transition(
            args.improvement_id, event_type, actor, payload, root=repo)
    if as_json:
        print(json.dumps(candidate, ensure_ascii=False, indent=2))
    else:
        print("{}\t{}\t{}\t{}".format(
            candidate["improvement_id"], candidate["state"],
            candidate["target_layer"], candidate["title"]))
    return 0


def cmd_forks(repo: Path, args) -> int:
    """有限二叉树的命令行。⛔ 本层不做「该不该分」的判断——那在卡里、在 references/forks.md。"""
    import forks as fork_mod

    task = args.task
    if not task:
        print("缺 --task：分叉树挂在卡上，不挂在会话上", file=sys.stderr)
        return 3
    action = args.action or "status"
    try:
        directory = task_dir(repo, task)
        if action == "plan":
            if not args.question:
                print("缺 --question：树根必须是那句要拍的话", file=sys.stderr)
                return 3
            slug = args.slug or "fork"
            path, fork = fork_mod.plan(repo, task, slug, args.question)
            _fork_log(directory, f"开分叉 {slug}：{args.question}")
            print(fork_mod.render_tree(fork))
            print(f"  下一步：`aurora forks split --task {task} --fork {slug} --node R --a \"…\" --b \"…\"`")
            return 0
        if action == "split":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.split(repo, task, fid, args.node or "R", args.a, args.b,
                                       tags_a=args.ta, tags_b=args.tb)
            _fork_log(directory, f"分叉 {fid} · {args.node or 'R'} → {args.a} ／ {args.b}")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "set":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.set_leaf(repo, task, fid, args.node, args.state,
                                           args.note, args.cost, args.attempts)
            _fork_log(directory, f"分叉 {fid} · {args.node} 记结果 {args.state}"
                                  f"（{args.note or '无备注'}）")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "list":
            rows = fork_mod.summary(repo, task)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
                return 0
            if not rows:
                print("这张卡还没有分叉树")
                return 0
            for row in rows:
                print(f"{row['fork']}　{row['question']}　→ "
                      + ("已定 " + row["decision"] + f"（{row['decided_by']}）" if row["decision"] else "未定")
                      + f"　叶 {len(row['leaves'])}")
            return 0
        if action == "status":
            if args.json:
                print(json.dumps(fork_mod.summary(repo, task), ensure_ascii=False, indent=2))
                return 0
            paths = fork_mod.list_forks(repo, task)
            if not paths:
                print("这张卡还没有分叉树")
                return 0
            for path in paths:
                fid = path.stem
                _, fork = fork_mod.load(repo, task, fid)
                print(fork_mod.render_tree(fork))
            return 0
        if action == "choose":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.choose(repo, task, fid, args.arm,
                                         by="user" if args.arm else "crew-default",
                                         reason=args.reason, redo=args.redo)
            d = fork["decision"]
            _fork_log(directory, f"分叉 {fid} 定臂 {d['arm']}（{d['by']}）")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "close":
            fid = _fork_id(repo, task, args.fork_id)
            fork, block = fork_mod.close(repo, task, fid, args.reason)
            _fork_log(directory, f"分叉 {fid} 收束，默认臂 {fork['decision']['arm']}，待用户复核")
            print(block)
            return 0
        if action == "advise":
            silent = not args.caught
            verdict, block = fork_mod.advise(repo, p=args.p, cost_arm=args.cost_arm,
                                             rework=args.rework, book=args.book,
                                             silent=silent, budget=args.budget)
            if args.json:
                print(json.dumps({"verdict": verdict, "silent": silent}, ensure_ascii=False))
            else:
                print(block)
            _fork_log(directory, f"费效比判定：{verdict}（{'静默错' if silent else '闸能抓住'}）")
            return 0
        if action == "predict":
            fid = _fork_id(repo, task, args.fork_id)
            _, fork = fork_mod.load(repo, task, fid)
            arm, why = fork_mod.predict(fork, fork_mod.prior_scores(repo))
            print(why if arm else why)
            return 0 if arm else 1
        if action == "audit":
            print(json.dumps(fork_mod.audit(repo), ensure_ascii=False, indent=2))
            return 0
        print(f"未知子动作：{action}", file=sys.stderr)
        return 3
    except fork_mod.ForkError as exc:
        print(exc.render(), file=sys.stderr)
        return 3


def _fork_id(repo, task, given):
    import forks as fork_mod
    if given:
        return given
    paths = fork_mod.list_forks(repo, task)
    if not paths:
        raise fork_mod.ForkError("这张卡还没有分叉树",
                                 fix=f"先 `aurora forks plan --task {task} --slug <短名> --question \"…\"`")
    if len(paths) > 1:
        raise fork_mod.ForkError("这张卡挂着不止一棵树，必须 --fork 指明",
                                 fix="现存的树：" + "、".join(p.stem for p in paths))
    return paths[0].stem


def _fork_log(directory, message):
    """航海日志里留一行。⛔ 分叉不留痕＝事后说不清「当时为什么走这条」。"""
    try:
        log(directory, message)
    except OSError:
        pass


def cmd_crew(repo: Path, args) -> int:
    """船员子命令：show / assign / probe / reset。

    ⛔ 本命令不裁决、不动 state。它只回答「谁在船上、还活着吗」。
    """
    action = getattr(args, "action", "show") or "show"
    as_json = bool(getattr(args, "json", False))

    if action == "reset":
        cfg = crew.crew_path(repo)
        if cfg.exists():
            cfg.unlink()
            print(f"已清空船员配置 {cfg}（下次 run 会要求重新选角）")
        else:
            print("本来就没有船员配置")
        return 0

    if action == "models":
        # 看「手上有什么、能填什么」（2026-11-25 加）。
        # ⛔ 只给候选，不判可用——真落档要 crew probe 跑一次回执。
        import crew_harness
        role = getattr(args, "role", None) or "captain"
        if as_json:
            h = crew_harness.current_harness()
            rec = crew_harness.recommend(role, h)
            print(json.dumps({
                "harness": h,
                "installed": crew_harness.detect_harnesses(),
                "tiers": rec.get("tiers"),
                "models": rec.get("models"),
                "suggested": crew_harness.suggest_for_role(role, rec.get("models") or []),
                "note": rec.get("note"),
            }, ensure_ascii=False, indent=2))
            return 0
        print(crew_harness.describe(role))
        return 0

    if action == "probe":
        state = crew.load(repo)
        result = crew.probe(state)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(crew.describe(state))
            for role, res in (result.get("roles") or {}).items():
                # 待核（GUI 席）既不是 ✓ 也不是 ✗：没核过 ≠ 不可用，⛔ 不拿 ✗ 填这个空。
                mark = ("✓" if res.get("ok") is True
                        else ("…" if (res.get("pending_host") or res.get("unverifiable")) else "✗"))
                line = f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}"
                # 深度探活时把落档模型打出来——这才是「点名成功」的证据，
                # ⛔ 只打 exe 等于又回到「可执行文件在就算活」的假阳性。
                m = res.get("model") or {}
                if res.get("pending_host"):
                    line += "  [待宿主核：档位只认界面落档]"
                elif res.get("unverifiable"):
                    line += "  [核不到落档：放行并记账（回执不带模型身份）]"
                elif m.get("ok"):
                    line += f"  [{m.get('provider')}/{m.get('model')}]"
                elif m:
                    line += f"  [{m.get('reason', '模型探活失败')}]"
                print(line)
                # 探活失败给修法（A·B3）：⛔ 不只报「不可用」。
                if not res.get("ok") and res.get("fix"):
                    print("      fix：{}".format(res["fix"]))
            pending = result.get("pending_host") or []
            unver = result.get("unverifiable") or []
            if result.get("ok") and (pending or unver):
                extra = []
                if pending:
                    extra.append("… 待宿主核 {} 席：{}（发船不拦，档位未自证）"
                                 .format(len(pending), "、".join(pending)))
                if unver:
                    extra.append("… 核不到落档 {} 席：{}（发船不拦，已记账）"
                                 .format(len(unver), "、".join(unver)))
                print("✓ 无不可用席；" + "；".join(extra))
            else:
                print(("✓ 全员可用" if result.get("ok") else "✗ 有角色不可用，按上面的 fix 逐席处理"))
        return 0 if result.get("ok") else 1

    if action == "landing":
        state = crew.load(repo)
        if not state:
            print("还没有船员配置：先 `aurora crew assign`", file=sys.stderr)
            return EXIT_FAIL
        role = (args.role or "").strip()
        if not role:
            print("crew landing 要给 --role（sailor／captain／mate／second_mate）", file=sys.stderr)
            return EXIT_FAIL
        if args.landing_file:
            try:
                readback = Path(args.landing_file).read_text(encoding="utf-8")
            except OSError as exc:
                print(f"读回文件读不出来：{exc}", file=sys.stderr)
                return EXIT_FAIL
        elif args.landing_text:
            readback = args.landing_text
        else:
            print("crew landing 要给 --file 或 --text（读回的正文，末行带 __AUR_LANDING__）",
                  file=sys.stderr)
            return EXIT_FAIL
        res = crew.landing(state, role, readback, repo=repo)
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif res.get("ok"):
            print(f"✓ {role} 落档核过：{res.get('provider')}/{res.get('model')}（记在 {res.get('landed_at')}）")
            print("  台账仍要逐字写清「读的是界面标签」，⛔ 别把这一行当档位证明本身")
        else:
            print(f"✗ {role} 落档没核过：{res.get('reason')}", file=sys.stderr)
        return 0 if res.get("ok") else EXIT_FAIL

    if action == "assign":
        state = crew.load(repo) or json.loads(json.dumps(crew.CREW_SCHEMA))
        # 两个解析器在 assign 全程都要用（--say 分支与交互分支），⛔ 别在分支里 import。
        import crew_resolve as crew_resolve_mod
        import crew_harness
        # ── 随口说（2026-11-25 加）────────────────────────────────────────
        # 用户说「船长用 gemini」「大副随便」时，不必记 provider/model 全名。
        # 解析器只把「称呼」翻成候选；真落档靠探活回执（本地AI通道 38／45 号档：
        # 在册≠可调、旧 id 漂移、静默回退——三条都要求「真跑一次才认」）。
        said = getattr(args, "say", None) or []
        if said:
            resolved = []
            for line in said:
                r = crew_resolve_mod.resolve(line)
                if r.get("hint"):
                    print(f"⚠️ {r['hint']}", file=sys.stderr)
                if not r.get("ok"):
                    print(f"✗ 读不懂「{line}」：{r.get('reason')}", file=sys.stderr)
                    return 2
                role = r["role"]
                if r.get("any"):
                    # 「随便」：按角色给默认候选，逐个探活，第一个真落档的胜出
                    picks = crew_resolve_mod.candidates_for_any(role)
                    resolved.append((role, picks, line))
                else:
                    resolved.append((role, [r["model"]], line))

            # 先把理解摆出来（--dry-run 就停在这）
            print("我读成了这样：")
            for role, picks, line in resolved:
                names = " / ".join(f"{p['provider']}/{p['model']}" for p in picks)
                tag = "（你说随便，我按角色挑）" if len(picks) > 1 else ""
                print(f"  {role:12} ← 「{line}」 → {names} {tag}")
            if getattr(args, "crew_dry_run", False):
                print("\n（--dry-run：没落盘、没探活。去掉 --dry-run 才真配。）")
                return 0

            # 真配：逐个探活，第一个落档的胜出
            for role, picks, line in resolved:
                chosen = None
                for cand in picks:
                    cmd = crew_resolve_mod.build_command(role, cand["provider"], cand["model"])
                    probe = crew.probe_model(cmd, {"provider": cand["provider"],
                                                   "model": cand["model"]})
                    if probe.get("ok"):
                        chosen = (cand, cmd, probe)
                        break
                    print(f"  · {role} 试 {cand['provider']}/{cand['model']}："
                          f"{probe.get('reason', '不可用')[:80]}", file=sys.stderr)
                if chosen is None:
                    print(f"✗ {role}：候选全不可用，这条角色没配上", file=sys.stderr)
                    return 1
                cand, cmd, probe = chosen
                # 换首选＝旧首选自动降 fallback[0]，旧链顺位后移（2026-11-29 教师令）
                state[role] = crew.rotate_on_assign(state.get(role) or {}, cmd,
                                                    {"provider": cand["provider"],
                                                     "model": cand["model"]})
                print(f"✓ {role} → {cand['provider']}/{cand['model']}"
                      f"（探活落档已核）")
        # 命名参数优先；没给的保留原值（⛔ 不静默清空）
        given = {
            "sailor": args.sailor,
            "sailor_fix": args.sailor_fix,
            "captain": args.captain,
            "mate": args.mate,
            "second_mate": args.second_mate,
        }
        # --say 已经配过的角色，不再进交互问话
        said_roles = {role for role, _p, _l in (resolved if said else [])}
        interactive = (sys.stdin.isatty() and not any(v for v in given.values())
                       and not said_roles)
        if interactive:
            # 先报「你手上有什么」（2026-11-25 加）：用户多半只装了一个 harness，
            # 他说的模型名是那个 harness 里的。⛔ 别让他背一张全宇宙的表。
            import crew_harness
            print(crew_harness.describe("captain"))
            print()
            print("选角：只逼两个必填（水手、船长）。其余回车＝不要。")
            print("模型那一栏：填编号、填名字、说「随便」，或者直接回车＝你自己拼命令。")
            print("⛔ 别填恒 0 的命令（echo ok / python3 -c \"pass\"）——那会让整道闸变装饰。\n")

            rec = crew_harness.recommend("captain")
            picks_for = {r: crew_harness.suggest_for_role(r, rec.get("models") or [])
                         for r in ("sailor", "captain", "mate", "second_mate")}

            prompts = [
                ("sailor", "Q1 水手：首轮实现命令？（或模型名／编号）", False),
                ("sailor_fix", "Q1b 水手：上一轮没过时怎么修？（回车＝不修，只跑一次）", True),
                ("captain", "Q2 船长：唯一有通过权的评审命令？（或模型名／编号）", False),
                ("mate", "Q3 大副：分歧时第二眼？（无通过权，回车＝不要）", True),
                ("second_mate", "Q4 二副：第三个意见？（无通过权，回车＝不要）", True),
            ]
            for key, question, optional in prompts:
                role_key = "sailor" if key == "sailor_fix" else key
                picks = picks_for.get(role_key) or []
                if picks:
                    print(f"  {role_key} 推荐：" + "  ".join(
                        f"[{i+1}] {n}" for i, n in enumerate(picks)))
                suffix = "（回车＝不要）" if optional else "（必填）"
                while True:
                    try:
                        ans = input(f"  {question} {suffix} ").strip()
                    except EOFError:
                        ans = ""
                    if not ans and optional:
                        given[key] = None
                        break
                    if not ans:
                        print("    这一项必填，不能空着。")
                        continue
                    # 编号 → 换成模型名（⛔ 清单外的名字原样收，探活会核）
                    if ans.isdigit():
                        idx = int(ans) - 1
                        if 0 <= idx < len(picks):
                            ans = picks[idx]
                        else:
                            print("    编号超范围，当作没填。")
                            continue
                    # 「随便」→ 按角色挑第一个候选
                    if crew_resolve_mod.wants_any(ans):
                        ans = crew_resolve_mod.candidates_for_any(role_key)[0]["model"]
                    # 只写了模型名（不是完整命令）→ 拼成命令
                    if " " not in ans:
                        ans = crew_resolve_mod.build_command(role_key, "", ans)
                    given[key] = ans
                    break
        # 落盘
        for key in ("sailor", "captain", "mate", "second_mate"):
            if given.get(key):
                # 命名参数换首选同样走降位（旧首选→fallback[0]，旧链后移）
                state[key] = crew.rotate_on_assign(state.get(key) or {}, given[key])
        if given.get("sailor_fix"):
            state.setdefault("sailor", {})["fix_command"] = given["sailor_fix"]
        # 模型二元组（可选，JSON）——四个角色都收
        for key, raw in (("sailor", args.sailor_model), ("captain", args.captain_model),
                         ("mate", getattr(args, "mate_model", None)),
                         ("second_mate", getattr(args, "second_mate_model", None))):
            if raw:
                try:
                    state.setdefault(key, {})["model"] = json.loads(raw)
                except Exception as e:
                    print(f"⚠️ {key} 的模型二元组不是合法 JSON，已忽略：{e}", file=sys.stderr)
        state["probed_at"] = utc_now()
        probe_res = crew.probe(state)
        state["probe_ok"] = probe_res.get("ok")
        # 软限制：船长与大副最好不要同一模型（意见多样性）。只告警不拦——
        # 单通道用户没得选，硬拦会把人挡在门外（2026-11-29 教师令）。
        for a, b, m in crew.model_conflicts(state):
            print(f"⚠️ {a} 与 {b} 用了同一个模型 {m}——两席同源会稀释分歧信号，"
                  f"建议换掉一个（软限制，不拦）", file=sys.stderr)

        miss = crew.missing_roles(state)
        if miss:
            print(f"✗ 还缺必填角色：{', '.join(miss)}——配置已存，但 run 会被拦", file=sys.stderr)
            crew.save(repo, state)
            return 1
        path = crew.save(repo, state)
        if as_json:
            print(json.dumps({"ok": True, "path": str(path), "crew": state,
                              "probe": probe_res}, ensure_ascii=False, indent=2))
        else:
            print(f"✓ 船员已定，写入 {path}")
            print(crew.describe(state))
            for role, res in (probe_res.get("roles") or {}).items():
                mark = "✓" if res.get("ok") else "✗"
                print(f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}")
            if not probe_res.get("ok"):
                print("⚠️ 有角色探活失败——run 前请先修好，否则会被拦", file=sys.stderr)
        return 0

    # show
    state = crew.load(repo)
    # show 只做浅探活（查可执行文件）：深度探活要真跑模型，几十秒，看配置时不该付这个钱。
    # 深度探活在 run 前的船员闸与 crew probe 里做。
    probe_res = crew.probe(state, deep=False)
    if as_json:
        print(json.dumps({"crew": state, "probe": probe_res,
                          "missing": crew.missing_roles(state)},
                         ensure_ascii=False, indent=2))
    else:
        # 生效配置视图（A·B6）：每席的命令（抹凭据）＋模型二元组。
        print(crew.describe_effective(state))
        miss = crew.missing_roles(state)
        if miss:
            print(f"  缺必填角色：{', '.join(miss)}")
            print("  下一步：aurora crew assign")
        for role, res in (probe_res.get("roles") or {}).items():
            mark = "✓" if res.get("ok") else "✗"
            print(f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}")
            if not res.get("ok") and res.get("fix"):
                print("      fix：{}".format(res["fix"]))
    return 0


def main():
    parser = build_parser()
    args, rest = parser.parse_known_args()
    if args.command in PASSTHROUGH:
        # 子命令之后的参数才属于子脚本；命令之前的未知全局选项仍按原 CLI 报错。
        if not rest or rest == sys.argv[-len(rest):]:
            repo = Path(args.repo).resolve() if args.repo else find_store_root(Path.cwd()) or Path.cwd()
            return passthrough(PASSTHROUGH[args.command], repo, rest)
    if rest:
        parser.error("unrecognized arguments: " + " ".join(rest))
    # 全局 --json 与子命令 --json 用不同 dest，避免 argparse 同名覆盖；这里合并成一个事实。
    args.json = bool(getattr(args, "json", False) or getattr(args, "json_sub", False))
    # 实时航海日志：默认开（打到 stderr）。--json 时关掉——stdout 要留给机器读的 JSON，
    # 日志混进 stderr 会污染 CI 的日志采集；--quiet 显式关。
    # 1.26.2（用户令 2026-11-26）：镜像默认开——GUI harness 里 stderr 被吞，默认关等于默认看不见。
    # 关法三条：--no-log-stdout ／ AURORA_LOG_STDOUT=0 ／ --quiet；--json 时无条件关（stdout 留给机器）。
    mirror = (not getattr(args, "no_log_stdout", False)) \
        and os.environ.get("AURORA_LOG_STDOUT", "").strip() not in ("0", "false", "off")
    set_echo(not args.json and not getattr(args, "quiet", False),
             mirror_stdout=(not args.json) and mirror)
    repo = Path(args.repo).resolve() if args.repo else Path.cwd().resolve()
    # 库根向上查找（2026-11-27 加，D3）：`--repo` 缺省是「当前目录」，在子目录里跑就会静默开出
    # 一个平行库（病灶：skills/<技能>/.aurora 就是这么生出来的，同一张卡被重复收录）。
    # 规矩：给了 --repo 就按它来（⛔ 不改显式语义）；没给则从 cwd 向上找已有库，
    # 找到就沿用并说一声，找不到才在当前目录建库并打印「新建库于 <路径>」。
    # ⛔ 不静默迁移既有库——搬家是另一件事。
    if not args.repo:
        found = find_store_root(Path.cwd())
        if found is not None and found != repo:
            print("库根  从 {} 向上找到已有库：{}（⛔ 不在当前目录另开一个）"
                  .format(Path.cwd(), found), file=sys.stderr)
            repo = found
        elif found is None and args.command in ("init", "intake"):
            print("新建库于 {}".format(repo / DEFAULT_STORE), file=sys.stderr)
    if args.command == "forks":
        return cmd_forks(repo, args)
    if args.command == "crew":
        return cmd_crew(repo, args)
    if args.command == "approve":
        directory = repo / ".aurora" / "tasks" / args.task
        paths = [x for x in args.paths.split(",") if x]
        record = executor_layer.issue_approval(directory, args.action, paths,
                                               attempt=_attempt_no(directory), ttl_s=args.ttl)
        print("approved once: %s" % record["fingerprint"])
        print("expires: %s" % record["expires_at"])
        return 0
    if args.command == "selftest":
        selftest = SKILL_ROOT / "scripts" / "selftest.py"
        if not selftest.exists():
            print("selftest missing", file=sys.stderr)
            return 2
        return subprocess.run([sys.executable, str(selftest)], check=False).returncode
    try:
        if args.command == "improve":
            return cmd_improve(repo, args)
        if args.command == "init":
            return init(repo, args.file, force=getattr(args, "force", False))
        if args.command == "intake":
            paths = list(args.file or [])
            directory = Path(args.dir) if args.dir else (repo / INBOX)
            if not directory.is_absolute():
                directory = repo / directory
            if not paths:
                paths = sorted(str(item) for item in directory.glob("*")
                               if item.suffix in (".md", ".json") and item.is_file())
                if not paths:
                    print("没有可收的卡：{} 下没有 .md／.json".format(directory), file=sys.stderr)
                    return 2
            return intake(repo, paths, force=args.force, dry=args.intake_dry,
                          no_chain=args.no_chain)
        if args.command == "preflight":
            ids = [item.strip() for item in args.tasks.split(",") if item.strip()] if args.tasks else None
            return preflight_batch(repo, ids, chain_mode=args.skills_mode)
        if args.command == "skills":
            root = Path(args.root) if args.root else skills_root_now()
            if args.build:
                extra = None
                if args.extra:
                    extra = json.loads(Path(args.extra).read_text(encoding="utf-8"))
                data = skillchain.build_manifest(root, extra=extra)
                target = root / skillchain.MANIFEST_NAME
                write_json(target, data)
                print("WROTE {}（{} 条）".format(target, len(data["skills"])))
            if args.skills_list:
                for entry in skillchain.index(root, "scan"):
                    print("{}\t{}\t{}".format(entry["name"], entry["dir"], entry["kind"]))
            if not args.build and not args.skills_list:
                print("用 --build 出清单，或 --list 看索引", file=sys.stderr)
                return 2
            return 0
        if args.command == "dry-run":
            return dry_run(repo)
        if args.command == "doctor":
            return doctor(repo, as_json=getattr(args, "json", False))
        if args.command == "patrol":
            import patrol
            report = patrol.inspect(repo, execute=bool(getattr(args, "execute", False)))
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json
                  else patrol.render(report))
            return 0
        if args.command == "board":
            import coordination
            if args.post:
                if not args.task or not args.to:
                    print("board --post 需要 --task 与至少一个 --to", file=sys.stderr)
                    return 2
                row = coordination.post(repo, args.task, args.to, args.kind, args.post,
                                        task_id=args.task, wait_key=args.wait_key)
                print(json.dumps(row, ensure_ascii=False, indent=2) if args.json
                      else "board #{} {} → {}：{}".format(row["id"], row["sender"], ",".join(row["recipients"]), row["summary"]))
                return 0
            rows = coordination.read_board(repo, recipient=args.task)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    print("#{} {} → {} [{}] {}".format(row["sequence"], row["sender"],
                          ",".join(row["recipients"]), row["kind"], row["summary"]))
                if not rows:
                    print("号令板还没有消息")
            return 0
        if args.command == "brief":
            return cmd_brief(repo, args)
        if args.command == "status":
            voice = "plain" if getattr(args, "voice_plain", False) else getattr(args, "voice", None)
            if not args.task:
                return status_all(repo, as_json=getattr(args, "json", False),
                                  stale_days=getattr(args, "stale_days", 7),
                                  portable=getattr(args, "portable", False), voice=voice,
                                  quiet=bool(getattr(args, "quiet", False)))
            return status(repo, args.task, as_json=getattr(args, "json", False), voice=voice)
        if args.command == "reply":
            path, payload = write_reply(repo, args.task, args.text, args.sender)
            print(f"reply written: {path}")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "codes":
            return cmd_codes(repo, as_json=getattr(args, "json", False),
                             fix=bool(getattr(args, "fix", False)))
        if args.command == "cardcheck":
            return cmd_cardcheck(repo, list(args.path or []),
                                 as_json=getattr(args, "json", False))
        if args.command == "logs":
            return cmd_logs(repo, args.task, tail=args.tail, since=args.since,
                            as_json=getattr(args, "json", False))
        if args.command == "view":
            from aurora_view import ensure_view, stop_views
            if args.stop:
                stop_views(repo=repo, port=args.port)
                return 0
            ensure_view(repo, args.task, open_browser=not args.no_browser,
                        port=args.port, host=args.host)
            return 0
        if args.command == "watch":
            return watch_task(repo, args.task, pid=args.pid, follow=args.follow,
                              interval=max(0.2, args.interval))
        if args.command == "wait":
            return cmd_wait(repo, args.task, timeout=args.timeout, interval=args.interval,
                            as_json=getattr(args, "json", False))
        if args.command == "inbox":
            return cmd_inbox(repo, as_json=getattr(args, "json", False),
                             read=bool(getattr(args, "read", False)),
                             task_id=getattr(args, "task", None))
        if args.command == "run":
            if getattr(args, "detach", False):
                return launch_detached(repo, args.task, cost=args.cost, resume=args.resume,
                                       rework=args.rework, as_json=getattr(args, "json", False),
                                       no_view=args.no_view)
            # 默认打开只读 GUI；它是显示层，启动失败只能警告，⛔ 不能阻断或改变 run 裁决。
            if not getattr(args, "no_view", False):
                try:
                    from aurora_view import ensure_view
                    ensure_view(repo, args.task,
                                stream=sys.stderr if getattr(args, "json", False) else sys.stdout)
                except Exception as exc:
                    print(f"航海日志 GUI 未启动（不影响本次 run）：{exc}", file=sys.stderr, flush=True)
            else:
                # 开船打印地址（2026-12-01，aurora-notify-p1）：--no-view 也要说一句，
                # ⛔ 静默略过。--json 时不打：stdout 要留给机器读的 JSON。
                if not getattr(args, "json", False):
                    print_view_skipped()
            return run_task(repo, args.task, args.cost, resume=getattr(args, "resume", False),
                            rework=getattr(args, "rework", False),
                            as_json=getattr(args, "json", False))
        if args.command == "hold":
            _scope = args.scope or (("skill:" + args.scope_skill) if args.scope_skill else None)
            return hold_cli(repo, scope=_scope, task_id=args.task, reason=args.reason,
                            release=args.release, list_only=args.list_only,
                            until_hours=args.until_hours,
                            as_json=getattr(args, "json", False))
        if args.command == "sources":
            return sources_cli(repo, args.task, advance=args.ok, fail_name=args.fail_name,
                               as_json=getattr(args, "json", False))
        if args.command == "atmosphere":
            return atmosphere_cli(repo, args.task, slot=args.slot, set_text=args.set_text,
                                  clear=args.clear, as_json=getattr(args, "json", False),
                                  prompt_only=getattr(args, "prompt_only", False),
                                  lang=getattr(args, "lang", "zh"))
        if args.command == "deliver":
            return deliver_cli(repo, args.task, args.status, args.key, note=args.note,
                               as_json=getattr(args, "json", False))
        if args.command == "diff":
            return diff_task(repo, args.task, patch=args.patch,
                             as_json=getattr(args, "json", False))
        if args.command == "commit":
            if not args.yes:
                print("commit requires --yes", file=sys.stderr)
                return 3
            # 人机门（2026-11-23 加）：--yes 只是标志位，⛔ 不是在场证明。
            # 非交互终端（cron／git hook／无人值守）默认拒；要在脚本里提交须显式声明
            # AURORA_MANUAL_COMMIT=1，等于「这一次由人签字」。
            if not sys.stdin.isatty() and os.environ.get("AURORA_MANUAL_COMMIT") != "1":
                print(
                    "commit 必须来自交互终端；非交互调用需 AURORA_MANUAL_COMMIT=1（人工当次签字）",
                    file=sys.stderr,
                )
                return 3
            return commit_task(repo, args.task, message=getattr(args, "message", None),
                               land=False if getattr(args, "no_land", False) else None)
        if args.command == "autocommit":
            return autocommit_task(repo, args.task, message=getattr(args, "message", None),
                                   land=False if getattr(args, "no_land", False) else None)
        if args.command == "land":
            return land_task(repo, args.task, as_json=getattr(args, "json", False))
        if args.command == "clean":
            if getattr(args, "orphans", False):
                return clean_orphans(repo, prune=getattr(args, "prune", False))
            if getattr(args, "all_clean", False):
                # 先干跑再执行（B3）：默认干跑；真收要 --yes 且必须在交互终端。
                dry = getattr(args, "clean_dry", False) or not getattr(args, "yes", False)
                if not dry and not sys.stdin.isatty():
                    print("clean --all-clean 真收必须来自交互终端；非交互只能干跑",
                          file=sys.stderr)
                    return EXIT_NEEDS_HUMAN
                return clean_all(repo, dry_run=dry)
            if not args.task:
                print("clean 需要 --task，或 --all-clean／--orphans", file=sys.stderr)
                return EXIT_FAIL
            # 2026-11-28 修：`--task` 这条路原先没把 `--dry-run` 传下去，
            # 于是 `clean --task X --dry-run` 静默地**真删**了 worktree（当天实测删掉一张）。
            # 干跑必须真干跑：参数一路传到 clean_task 的 dry_run。
            return clean_task(repo, args.task, force=getattr(args, "force", False),
                              dry_run=getattr(args, "clean_dry", False))
    except AuroraError as exc:
        # 带出路的错误：先打错在哪，再打 fix；⛔ 不吞 fix。
        print(exc.render(), file=sys.stderr)
        return exc.code if exc.code is not None else EXIT_FAIL
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_FAIL
    return 2


if __name__ == "__main__":
    sys.exit(main())
