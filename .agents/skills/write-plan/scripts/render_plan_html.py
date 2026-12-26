#!/usr/bin/env python3
"""Render L0+L1 Markdown plans as dual-mode interactive HTML (plan peeks & difftastic review)."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TAILWIND_CDN = "https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"
SRES_LAYERS = [
    "sres_egui",
    "System",
    "main_bus",
    "apu",
    "components",
    "common",
    "tests",
    "infra",
]
MAX_DIFF_BYTES = 512 * 1024
CONTEXT_LINES = 3
DEFAULT_PEEK_LINES = 40


def run_cmd(
    cmd: list[str],
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 30,
    check: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=check,
    )


def git_root_from(path: str | Path | None) -> Path:
    cwd = Path(path) if path else Path.cwd()
    r = run_cmd(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"Not a git repository: {cwd}")
    return Path(r.stdout.decode("utf-8", errors="replace").strip())


def git_rev_parse(repo: Path, rev: str) -> str | None:
    r = run_cmd(["git", "rev-parse", "--verify", rev], cwd=repo)
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", errors="replace").strip()


def git_remote_github_base(repo: Path) -> str | None:
    r = run_cmd(["git", "remote", "get-url", "origin"], cwd=repo)
    if r.returncode != 0:
        return None
    url = r.stdout.decode("utf-8", errors="replace").strip()
    m = re.match(r"^git@github\.com:([^/]+/[^/]+?)(?:\.git)?$", url)
    if m:
        return f"https://github.com/{m.group(1)}"
    m = re.match(r"^https?://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if m:
        return f"https://github.com/{m.group(1)}"
    return None


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def classify_layer(relpath: str) -> str:
    p = relpath.replace("\\", "/").removeprefix("./")
    if p.startswith("sres_egui/tests/"):
        return "tests"
    if p.startswith("sres_egui/"):
        return "sres_egui"
    if p.startswith(("sres_emulator/tests/", "sres_emulator/benches/", "sres_emulator/fuzz/")):
        return "tests"
    if p in ("sres_emulator/src/lib.rs", "sres_emulator/src/debugger.rs"):
        return "System"
    if p.startswith("sres_emulator/src/main_bus/"):
        return "main_bus"
    if p.startswith("sres_emulator/src/apu/"):
        return "apu"
    if p.startswith("sres_emulator/src/components/"):
        return "components"
    if p.startswith("sres_emulator/src/common/"):
        return "common"
    return "infra"


def normalize_relpath(raw: str, repo: Path) -> str:
    s = raw.strip()
    if s.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        s = urllib.parse.unquote(parsed.path)
    repo_str = str(repo.resolve())
    if s.startswith(repo_str + "/"):
        return s[len(repo_str) + 1 :].removeprefix("./")
    if s == repo_str:
        return ""
    if os.path.isabs(s):
        try:
            rel = os.path.relpath(s, repo_str)
            if not rel.startswith(".."):
                return rel.replace("\\", "/")
        except ValueError:
            pass
    return s.replace("\\", "/").removeprefix("./")


def strip_md_inline(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text.strip()


@dataclass
class TargetRef:
    label: str
    relpath: str
    start_line: int | None = None
    end_line: int | None = None
    is_new: bool = False
    layer: str = "infra"


@dataclass
class Decision:
    id: str
    title: str
    default: str
    alternative: str


@dataclass
class Step:
    num: int
    id: str
    title: str
    tags: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    risk: str = ""
    deviation: str = ""
    commit_hint: str = ""
    targets: list[TargetRef] = field(default_factory=list)
    layers: list[str] = field(default_factory=list)


@dataclass
class ParsedPlan:
    title: str = "Implementation Plan"
    delta_title: str = ""
    delta_bullets: list[str] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    decisions: list[Decision] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)


def parse_targets(raw: str, repo: Path) -> list[TargetRef]:
    targets: list[TargetRef] = []
    seen: set[tuple[str, int | None, int | None]] = set()
    pattern = re.compile(
        r"(?:\[(?P<label>[^\]]+)\]\((?P<url>file://[^)]+|[^)\s]+)\)|`(?P<bt>[^`]+)`)"
        r"(?P<tail>(?:\s*\*\(new\)\*|\s*\(new\))?)"
    )
    for m in pattern.finditer(raw):
        is_new = bool(m.group("tail") and "new" in m.group("tail").lower())
        start_line: int | None = None
        end_line: int | None = None
        if m.group("url"):
            label = m.group("label").strip()
            url = m.group("url").strip()
            if not url.startswith("file://") and ("http://" in url or "https://" in url):
                continue
            path_part, _, frag = url.partition("#")
            if frag:
                lm = re.match(r"L(\d+)(?:-L?(\d+))?", frag)
                if lm:
                    start_line = int(lm.group(1))
                    end_line = int(lm.group(2)) if lm.group(2) else start_line
            relpath = normalize_relpath(path_part, repo)
        else:
            bt = m.group("bt").strip()
            if not bt or " " in bt:
                continue
            label = bt
            if "#" in bt:
                bt_path, _, frag = bt.partition("#")
                lm = re.match(r"L(\d+)(?:-L?(\d+))?", frag)
                if lm:
                    start_line = int(lm.group(1))
                    end_line = int(lm.group(2)) if lm.group(2) else start_line
                bt = bt_path
            else:
                cm = re.match(r"^(.+?):L?(\d+)(?:-L?(\d+))?$", bt)
                if cm:
                    bt = cm.group(1)
                    start_line = int(cm.group(2))
                    end_line = int(cm.group(3)) if cm.group(3) else start_line
            relpath = normalize_relpath(bt, repo)
        if not relpath:
            continue
        key = (relpath, start_line, end_line)
        if key in seen:
            continue
        seen.add(key)
        targets.append(
            TargetRef(
                label=label,
                relpath=relpath,
                start_line=start_line,
                end_line=end_line,
                is_new=is_new,
                layer=classify_layer(relpath),
            )
        )
    return targets


def parse_plan_markdown(md_text: str, repo: Path) -> ParsedPlan:
    plan = ParsedPlan()
    lines = md_text.splitlines()
    section = ""
    subsection = ""
    current_step: Step | None = None
    in_delta_quote = False
    decision_rows: list[str] = []

    def finish_step() -> None:
        nonlocal current_step
        if current_step is not None:
            layer_set = {t.layer for t in current_step.targets}
            current_step.layers = [l for l in SRES_LAYERS if l in layer_set]
            plan.steps.append(current_step)
            current_step = None

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        if plan.title == "Implementation Plan" and stripped.startswith("# ") and not stripped.startswith("## "):
            plan.title = strip_md_inline(stripped[2:].strip())
            continue

        if stripped.startswith(">"):
            q = stripped[1:].strip()
            if q.startswith("[!NOTE]"):
                in_delta_quote = True
                continue
            if "changed since" in q.lower():
                in_delta_quote = True
                plan.delta_title = strip_md_inline(q)
                continue
            if in_delta_quote and q.startswith("- "):
                plan.delta_bullets.append(strip_md_inline(q[2:].strip()))
                continue
            if in_delta_quote and not q:
                continue
        elif in_delta_quote:
            in_delta_quote = False

        if stripped.startswith("## "):
            finish_step()
            h = stripped[3:].strip()
            if re.search(r"\bL0\b|review header", h, re.IGNORECASE):
                section = "L0"
            elif re.search(r"\bL1\b|semantic steps", h, re.IGNORECASE):
                section = "L1"
            else:
                section = h
            subsection = ""
            continue

        if stripped.startswith("### "):
            h = stripped[4:].strip()
            if section == "L0":
                finish_step()
                if "decision" in h.lower():
                    subsection = "decisions"
                else:
                    subsection = h.lower()
                continue
            sm = re.match(
                r"^Step\s+(\d+)\s*(?:\(\s*`?#([A-Za-z0-9_-]+)`?\s*\))?\s*:\s*(.+)$",
                h,
            )
            if sm:
                finish_step()
                section = "L1"
                num = int(sm.group(1))
                sid = sm.group(2) or f"step-{num}"
                rest = sm.group(3).strip()
                tags: list[str] = []
                while True:
                    tm = re.search(r"\s*`?\[([A-Za-z][A-Za-z0-9 _/-]*)\]`?\s*$", rest)
                    if not tm:
                        break
                    tags.insert(0, tm.group(1).strip())
                    rest = rest[: tm.start()].strip()
                current_step = Step(num=num, id=sid, title=strip_md_inline(rest), tags=tags)
                continue

        if section == "L0" and subsection == "decisions":
            if stripped.startswith("|") and stripped.endswith("|"):
                decision_rows.append(stripped)
            continue

        if section == "L0" and not subsection:
            mm = re.match(r"^[-*]\s+\*\*([^*]+)\*\*\s*:\s*(.+)$", stripped)
            if mm:
                key = mm.group(1).strip().lower()
                plan.meta[key] = mm.group(2).strip()
            continue

        if current_step is not None:
            fm = re.match(r"^[-*]\s+\*\*([^*]+)\*\*\s*:\s*(.+)$", stripped)
            if fm:
                fkey = fm.group(1).strip().lower()
                fval = fm.group(2).strip()
                if fkey == "risk":
                    current_step.risk = strip_md_inline(fval)
                    continue
                if fkey == "deviation":
                    current_step.deviation = strip_md_inline(fval)
                    continue
                if fkey in ("commit", "commits"):
                    current_step.commit_hint = strip_md_inline(fval)
                    continue
                if fkey in ("targets", "target", "files"):
                    current_step.targets.extend(parse_targets(fval, repo))
                    continue
            if stripped.startswith(("- ", "* ")):
                current_step.bullets.append(stripped[2:].strip())
            elif line.startswith(("  - ", "  * ")) and current_step.bullets:
                current_step.bullets[-1] += " " + stripped[2:].strip()

    finish_step()

    # Parse Decisions pipe table
    if len(decision_rows) >= 2:
        data_rows = []
        for row in decision_rows:
            cells = [c.strip() for c in row.strip("|").split("|")]
            if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                continue
            data_rows.append(cells)
        if data_rows and data_rows[0][0].strip("#* ").lower() in ("", "id", "decision"):
            data_rows = data_rows[1:]
        for idx, cells in enumerate(data_rows, start=1):
            if len(cells) < 3:
                continue
            did = strip_md_inline(cells[0]) or f"D{idx}"
            dtitle = strip_md_inline(cells[1])
            ddefault = strip_md_inline(cells[2])
            dalt = strip_md_inline(cells[3]) if len(cells) >= 4 else ""
            plan.decisions.append(Decision(id=did, title=dtitle, default=ddefault, alternative=dalt))

    return plan


def read_file_bytes(repo: Path, ref: str | None, relpath: str) -> bytes | None:
    if ref is None or ref == "WORKTREE":
        full = repo / relpath
        if full.is_file():
            return full.read_bytes()
        return None
    r = run_cmd(["git", "show", f"{ref}:{relpath}"], cwd=repo)
    if r.returncode != 0:
        return None
    return r.stdout


def github_blob_url(gh_base: str | None, sha: str | None, relpath: str, start: int | None = None, end: int | None = None) -> str | None:
    if not gh_base or not sha:
        return None
    quoted = "/".join(urllib.parse.quote(seg) for seg in relpath.split("/"))
    url = f"{gh_base}/blob/{sha}/{quoted}"
    if start is not None:
        url += f"#L{start}"
        if end is not None and end != start:
            url += f"-L{end}"
    return url


def build_peeks(plan: ParsedPlan, repo: Path, plan_ref: str | None, gh_base: str | None) -> dict[str, list[dict[str, Any]]]:
    pin_sha = git_rev_parse(repo, plan_ref or "HEAD")
    peeks: dict[str, list[dict[str, Any]]] = {}
    for step in plan.steps:
        step_peeks: list[dict[str, Any]] = []
        for t in step.targets:
            copy_loc = f"{t.relpath}:{t.start_line}" if t.start_line else t.relpath
            gh_url = None if t.is_new else github_blob_url(gh_base, pin_sha, t.relpath, t.start_line, t.end_line)
            raw = None if t.is_new else read_file_bytes(repo, plan_ref, t.relpath)
            if raw is None:
                step_peeks.append(
                    {
                        "label": t.label,
                        "relpath": t.relpath,
                        "layer": t.layer,
                        "status": "new" if t.is_new else "missing",
                        "copyLoc": copy_loc,
                        "ghUrl": gh_url,
                        "startLine": t.start_line,
                        "endLine": t.end_line,
                        "lines": [],
                    }
                )
                continue
            if is_binary_bytes(raw):
                step_peeks.append(
                    {
                        "label": t.label,
                        "relpath": t.relpath,
                        "layer": t.layer,
                        "status": "binary",
                        "copyLoc": copy_loc,
                        "ghUrl": gh_url,
                        "sizeBytes": len(raw),
                        "lines": [],
                    }
                )
                continue
            all_lines = raw.decode("utf-8", errors="replace").splitlines()
            total = len(all_lines)
            if t.start_line is not None:
                f_start = max(1, t.start_line)
                f_end = min(total, t.end_line or t.start_line)
                w_start = max(1, f_start - CONTEXT_LINES)
                w_end = min(total, f_end + CONTEXT_LINES)
            else:
                f_start = f_end = None
                w_start = 1
                w_end = min(total, DEFAULT_PEEK_LINES)
            snippet = [
                {
                    "n": ln,
                    "text": all_lines[ln - 1],
                    "focus": bool(f_start is not None and f_end is not None and f_start <= ln <= f_end),
                }
                for ln in range(w_start, w_end + 1)
            ]
            step_peeks.append(
                {
                    "label": t.label,
                    "relpath": t.relpath,
                    "layer": t.layer,
                    "status": "ok",
                    "copyLoc": copy_loc,
                    "ghUrl": gh_url,
                    "totalLines": total,
                    "truncated": w_end < total and t.start_line is None,
                    "startLine": w_start,
                    "endLine": w_end,
                    "lines": snippet,
                }
            )
        peeks[step.id] = step_peeks
    return peeks


def resolve_difft_cmd(repo: Path) -> tuple[list[str] | None, str]:
    direct = shutil.which("difft")
    if direct:
        r = run_cmd([direct, "--version"], timeout=5)
        ver = r.stdout.decode("utf-8", errors="replace").splitlines()[0].strip() if r.returncode == 0 and r.stdout else "difft"
        return [direct], ver
    nix = shutil.which("nix")
    if nix and (repo / "flake.nix").is_file():
        cmd = [nix, "develop", str(repo), "--command", "difft"]
        r = run_cmd([*cmd, "--version"], cwd=repo, timeout=60)
        if r.returncode == 0 and r.stdout:
            ver = r.stdout.decode("utf-8", errors="replace").splitlines()[0].strip()
            return cmd, ver
    return None, "git diff (fallback)"


def merge_token_spans(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s[0], s[1]))
    merged: list[tuple[int, int, str]] = [ordered[0]]
    for start, end, hl in ordered[1:]:
        ps, pe, phl = merged[-1]
        if start <= pe and hl == phl:
            merged[-1] = (ps, max(pe, end), phl)
        elif start < pe:
            # Avoid overlapping segments
            if end > pe:
                merged.append((pe, end, hl))
        else:
            merged.append((start, end, hl))
    return merged


def line_segments(text: str, spans: list[tuple[int, int, str]]) -> list[dict[str, Any]]:
    if not spans:
        return [{"t": text, "c": False, "hl": ""}] if text else []
    merged = merge_token_spans(spans)
    segs: list[dict[str, Any]] = []
    pos = 0
    n = len(text)
    for start, end, hl in merged:
        s = max(pos, min(start, n))
        e = max(s, min(end, n))
        if s > pos:
            segs.append({"t": text[pos:s], "c": False, "hl": ""})
        if e > s:
            segs.append({"t": text[s:e], "c": True, "hl": hl})
        pos = e
    if pos < n:
        segs.append({"t": text[pos:], "c": False, "hl": ""})
    return segs


def parse_difft_json(
    payload: dict[str, Any],
    lhs_lines: list[str],
    rhs_lines: list[str],
    context: int = CONTEXT_LINES,
) -> tuple[str, str, list[dict[str, Any]], int, int]:
    """Normalize difftastic --display json output into hunked alignment rows."""
    language = str(payload.get("language") or "Text")
    status = str(payload.get("status") or "changed")
    if status == "unchanged":
        return "ast_unchanged", language, [], 0, 0

    lhs_marks: dict[int, list[tuple[int, int, str]]] = {}
    rhs_marks: dict[int, list[tuple[int, int, str]]] = {}
    for chunk in payload.get("chunks") or []:
        for entry in chunk:
            if not isinstance(entry, dict):
                continue
            for side, target in (("lhs", lhs_marks), ("rhs", rhs_marks)):
                info = entry.get(side)
                if not isinstance(info, dict):
                    continue
                ln = info.get("line_number")
                if not isinstance(ln, int):
                    continue
                spans = target.setdefault(ln, [])
                for ch in info.get("changes") or []:
                    if not isinstance(ch, dict):
                        continue
                    s = ch.get("start")
                    e = ch.get("end")
                    hl = str(ch.get("highlight") or "normal")
                    if isinstance(s, int) and isinstance(e, int) and e > s:
                        spans.append((s, e, hl))

    aligned: list[tuple[int | None, int | None]] = []
    raw_aligned = payload.get("aligned_lines")
    if isinstance(raw_aligned, list) and raw_aligned:
        for pair in raw_aligned:
            if isinstance(pair, list) and len(pair) == 2:
                aligned.append((pair[0], pair[1]))
    else:
        # Fallback ordering when aligned_lines is absent
        keys: set[tuple[int, int, int | None, int | None]] = set()
        for ln in lhs_marks:
            keys.add((ln, -1, ln, None))
        for ln in rhs_marks:
            keys.add((ln, ln, None, ln))
        for _, _, l_idx, r_idx in sorted(keys):
            aligned.append((l_idx, r_idx))

    changed_indices: list[int] = []
    added = 0
    removed = 0
    for i, (li, ri) in enumerate(aligned):
        l_ch = li is not None and li in lhs_marks
        r_ch = ri is not None and ri in rhs_marks
        l_only = li is not None and ri is None
        r_only = ri is not None and li is None
        if l_ch or r_ch or l_only or r_only:
            changed_indices.append(i)
            if l_ch or l_only:
                removed += 1
            if r_ch or r_only:
                added += 1

    if not changed_indices:
        return "ast_unchanged", language, [], 0, 0

    keep = [False] * len(aligned)
    for idx in changed_indices:
        lo = max(0, idx - context)
        hi = min(len(aligned), idx + context + 1)
        for j in range(lo, hi):
            keep[j] = True

    rows: list[dict[str, Any]] = []
    skipped = 0
    for i, (li, ri) in enumerate(aligned):
        if not keep[i]:
            skipped += 1
            continue
        if skipped > 0:
            rows.append({"type": "sep", "skipped": skipped})
            skipped = 0
        lhs_obj = None
        rhs_obj = None
        l_ch = li is not None and li in lhs_marks
        r_ch = ri is not None and ri in rhs_marks
        if li is not None and 0 <= li < len(lhs_lines):
            txt = lhs_lines[li]
            lhs_obj = {
                "n": li + 1,
                "changed": l_ch or ri is None,
                "segs": line_segments(txt, lhs_marks.get(li, [])),
            }
        if ri is not None and 0 <= ri < len(rhs_lines):
            txt = rhs_lines[ri]
            rhs_obj = {
                "n": ri + 1,
                "changed": r_ch or li is None,
                "segs": line_segments(txt, rhs_marks.get(ri, [])),
            }
        rows.append({"type": "row", "lhs": lhs_obj, "rhs": rhs_obj})
    if skipped > 0:
        rows.append({"type": "sep", "skipped": skipped})

    return "difft", language, rows, added, removed


def parse_unified_diff(diff_text: str) -> tuple[list[dict[str, Any]], int, int]:
    rows: list[dict[str, Any]] = []
    added = 0
    removed = 0
    old_ln = 0
    new_ln = 0
    for line in diff_text.splitlines():
        if line.startswith(("diff --git", "index ", "--- ", "+++ ")):
            continue
        hm = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$", line)
        if hm:
            old_ln = int(hm.group(1))
            new_ln = int(hm.group(2))
            rows.append({"type": "hunk", "text": line})
            continue
        if line.startswith("+"):
            added += 1
            rows.append({"type": "row", "lhs": None, "rhs": {"n": new_ln, "changed": True, "segs": [{"t": line[1:], "c": False, "hl": ""}]}})
            new_ln += 1
        elif line.startswith("-"):
            removed += 1
            rows.append({"type": "row", "lhs": {"n": old_ln, "changed": True, "segs": [{"t": line[1:], "c": False, "hl": ""}]}, "rhs": None})
            old_ln += 1
        elif line.startswith(" "):
            txt = line[1:]
            rows.append(
                {
                    "type": "row",
                    "lhs": {"n": old_ln, "changed": False, "segs": [{"t": txt, "c": False, "hl": ""}]},
                    "rhs": {"n": new_ln, "changed": False, "segs": [{"t": txt, "c": False, "hl": ""}]},
                }
            )
            old_ln += 1
            new_ln += 1
    return rows, added, removed


def compute_unified_git_diff(repo: Path, lhs_ref: str | None, rhs_ref: str | None, relpath: str) -> str:
    if rhs_ref == "WORKTREE":
        if lhs_ref is None:
            return run_cmd(["git", "diff", "--no-index", "-U3", "/dev/null", str(repo / relpath)], cwd=repo).stdout.decode("utf-8", errors="replace")
        return run_cmd(["git", "diff", "-U3", lhs_ref, "--", relpath], cwd=repo).stdout.decode("utf-8", errors="replace")
    if lhs_ref is None and rhs_ref is not None:
        return run_cmd(["git", "show", "-U3", "--pretty=format:", rhs_ref, "--", relpath], cwd=repo).stdout.decode("utf-8", errors="replace")
    assert lhs_ref is not None and rhs_ref is not None
    return run_cmd(["git", "diff", "-U3", f"{lhs_ref}..{rhs_ref}", "--", relpath], cwd=repo).stdout.decode("utf-8", errors="replace")


def diff_single_file(
    repo: Path,
    difft_cmd: list[str] | None,
    lhs_ref: str | None,
    rhs_ref: str | None,
    relpath: str,
    change_type: str,
    gh_base: str | None,
    commit_sha: str | None = None,
) -> dict[str, Any]:
    lhs_bytes = b"" if (change_type == "A" or lhs_ref is None) else (read_file_bytes(repo, lhs_ref, relpath) or b"")
    rhs_bytes = b"" if (change_type == "D" or rhs_ref is None) else (read_file_bytes(repo, rhs_ref, relpath) or b"")
    layer = classify_layer(relpath)
    gh_url = None if change_type == "D" else github_blob_url(gh_base, commit_sha or (None if rhs_ref == "WORKTREE" else rhs_ref), relpath)

    base_entry: dict[str, Any] = {
        "relpath": relpath,
        "layer": layer,
        "changeType": change_type,
        "commit": commit_sha[:7] if commit_sha else "",
        "ghUrl": gh_url,
    }

    if is_binary_bytes(lhs_bytes) or is_binary_bytes(rhs_bytes):
        return {
            **base_entry,
            "kind": "binary",
            "language": "Binary",
            "lhsBytes": len(lhs_bytes),
            "rhsBytes": len(rhs_bytes),
            "added": 0,
            "removed": 0,
            "rows": [],
            "rawUnified": [],
        }

    if lhs_bytes == rhs_bytes:
        return {
            **base_entry,
            "kind": "ast_unchanged",
            "language": "Text",
            "added": 0,
            "removed": 0,
            "rows": [],
            "rawUnified": [],
        }

    unified_text = compute_unified_git_diff(repo, lhs_ref, rhs_ref, relpath)
    u_rows, u_add, u_del = parse_unified_diff(unified_text)

    if len(lhs_bytes) > MAX_DIFF_BYTES or len(rhs_bytes) > MAX_DIFF_BYTES or difft_cmd is None:
        return {
            **base_entry,
            "kind": "unified",
            "language": Path(relpath).suffix.lstrip(".") or "Text",
            "added": u_add,
            "removed": u_del,
            "rows": u_rows,
            "rawUnified": [],
        }

    lhs_text = lhs_bytes.decode("utf-8", errors="replace")
    rhs_text = rhs_bytes.decode("utf-8", errors="replace")
    suffix = Path(relpath).suffix or ".txt"
    env = os.environ.copy()
    env["DFT_UNSTABLE"] = "yes"
    try:
        with tempfile.TemporaryDirectory(prefix="sres-difft-") as td:
            lp = Path(td) / f"lhs{suffix}"
            rp = Path(td) / f"rhs{suffix}"
            lp.write_text(lhs_text, encoding="utf-8")
            rp.write_text(rhs_text, encoding="utf-8")
            r = run_cmd([*difft_cmd, "--display", "json", str(lp), str(rp)], env=env, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            payload = json.loads(r.stdout.decode("utf-8", errors="replace"))
            if isinstance(payload, dict) and payload.get("status") in ("created", "deleted"):
                language = str(payload.get("language") or Path(relpath).suffix.lstrip(".") or "Text")
                return {
                    **base_entry,
                    "kind": "difft",
                    "language": language,
                    "added": u_add,
                    "removed": u_del,
                    "rows": u_rows,
                    "rawUnified": [],
                }
            if isinstance(payload, dict) and payload.get("status") in ("changed", "unchanged"):
                kind, language, rows, d_add, d_del = parse_difft_json(
                    payload,
                    lhs_text.splitlines(),
                    rhs_text.splitlines(),
                )
                return {
                    **base_entry,
                    "kind": kind,
                    "language": language,
                    "added": u_add if kind == "ast_unchanged" else d_add,
                    "removed": u_del if kind == "ast_unchanged" else d_del,
                    "rows": rows,
                    "rawUnified": u_rows if kind == "ast_unchanged" else [],
                }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        pass

    return {
        **base_entry,
        "kind": "unified",
        "language": Path(relpath).suffix.lstrip(".") or "Text",
        "added": u_add,
        "removed": u_del,
        "rows": u_rows,
        "rawUnified": [],
    }


def list_changed_files(repo: Path, base: str, head: str) -> dict[str, str]:
    """Return {relpath: change_type (A/M/D/R)} for base..head."""
    changed: dict[str, str] = {}
    if head == "WORKTREE":
        r = run_cmd(["git", "diff", "--name-status", "--find-renames", base], cwd=repo)
    else:
        r = run_cmd(["git", "diff", "--name-status", "--find-renames", f"{base}..{head}"], cwd=repo)
    for line in r.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if not parts:
            continue
        status = parts[0][0]
        rel = parts[-1].strip()
        if rel:
            changed[rel] = status
    if head == "WORKTREE":
        u = run_cmd(["git", "ls-files", "--others", "--exclude-standard"], cwd=repo)
        for rel in u.stdout.decode("utf-8", errors="replace").splitlines():
            rel = rel.strip()
            if rel and rel not in changed:
                changed[rel] = "A"
    return changed


def list_commits(repo: Path, base: str, head_rev: str) -> list[dict[str, Any]]:
    r = run_cmd(
        ["git", "log", "--reverse", "--format=%H%x00%s%x00%b%x1e", f"{base}..{head_rev}"],
        cwd=repo,
    )
    if r.returncode != 0:
        return []
    commits: list[dict[str, Any]] = []
    for rec in r.stdout.decode("utf-8", errors="replace").split("\x1e"):
        rec = rec.strip()
        if not rec:
            continue
        parts = rec.split("\x00", 2)
        sha = parts[0].strip()
        subj = parts[1].strip() if len(parts) > 1 else ""
        body = parts[2].strip() if len(parts) > 2 else ""
        fr = run_cmd(["git", "diff-tree", "--no-commit-id", "--name-status", "-r", "--root", "--find-renames", sha], cwd=repo)
        files: dict[str, str] = {}
        for line in fr.stdout.decode("utf-8", errors="replace").splitlines():
            fp = line.split("\t")
            if fp and fp[-1].strip():
                files[fp[-1].strip()] = fp[0][0]
        commits.append({"sha": sha, "subject": subj, "body": body, "files": files})
    return commits


def path_matches_target(relpath: str, target_rel: str) -> bool:
    t = target_rel.rstrip("/")
    if not t:
        return False
    return relpath == t or relpath.startswith(t + "/")


def build_review_data(
    plan: ParsedPlan,
    repo: Path,
    base_rev: str,
    head_rev: str,
    difft_cmd: list[str] | None,
    gh_base: str | None,
) -> dict[str, Any]:
    head_commit = "HEAD" if head_rev == "WORKTREE" else head_rev
    all_changed = list_changed_files(repo, base_rev, head_rev)
    commits = list_commits(repo, base_rev, head_commit)
    head_sha = git_rev_parse(repo, head_commit)

    # Identify step-tagged commits
    step_commits: dict[str, list[dict[str, Any]]] = {s.id: [] for s in plan.steps}
    step_by_id = {s.id.lower(): s for s in plan.steps}
    step_by_num = {s.num: s for s in plan.steps}

    for c in commits:
        text = f"{c['subject']}\n{c['body']}"
        matched_ids: set[str] = set()
        for m in re.finditer(r"\[(step-\d+)\]", text, re.IGNORECASE):
            sid = m.group(1).lower()
            if sid in step_by_id:
                matched_ids.add(step_by_id[sid].id)
        for s in plan.steps:
            if s.commit_hint and c["sha"][:7] in s.commit_hint:
                matched_ids.add(s.id)
        for sid in matched_ids:
            step_commits[sid].append(c)

    # Fallback: match step commit_hint SHAs even if outside tag syntax
    for s in plan.steps:
        if not step_commits[s.id] and s.commit_hint:
            for m in re.finditer(r"\b([0-9a-f]{7,40})\b", s.commit_hint):
                hint_sha = m.group(1)
                for c in commits:
                    if c["sha"].startswith(hint_sha):
                        step_commits[s.id].append(c)

    commit_index = {c["sha"]: idx for idx, c in enumerate(commits)}
    step_diffs: dict[str, list[dict[str, Any]]] = {}
    step_meta: dict[str, dict[str, Any]] = {}
    claimed_files: set[str] = set()
    any_tagged = any(bool(v) for v in step_commits.values())

    # First pass: commit-tagged steps
    for s in plan.steps:
        sc = step_commits[s.id]
        if not sc:
            continue
        indices = sorted(commit_index[c["sha"]] for c in sc if c["sha"] in commit_index)
        contiguous = bool(indices) and indices == list(range(indices[0], indices[-1] + 1))
        diffs: list[dict[str, Any]] = []
        if contiguous:
            first_sha = commits[indices[0]]["sha"]
            last_sha = commits[indices[-1]]["sha"]
            lhs_ref = git_rev_parse(repo, f"{first_sha}^")
            merged_files: dict[str, str] = {}
            for c in sc:
                for rel, ct in c["files"].items():
                    merged_files[rel] = ct
            for rel in sorted(merged_files):
                claimed_files.add(rel)
                ct = merged_files[rel]
                # Refine A/D across contiguous range if file exists in both or neither
                lhs_exists = lhs_ref is not None and read_file_bytes(repo, lhs_ref, rel) is not None
                rhs_exists = read_file_bytes(repo, last_sha, rel) is not None
                if not lhs_exists and rhs_exists:
                    ct = "A"
                elif lhs_exists and not rhs_exists:
                    ct = "D"
                elif not lhs_exists and not rhs_exists:
                    continue
                else:
                    ct = "M"
                diffs.append(diff_single_file(repo, difft_cmd, lhs_ref, last_sha, rel, ct, gh_base, commit_sha=last_sha))
        else:
            for c in sc:
                lhs_ref = git_rev_parse(repo, f"{c['sha']}^")
                for rel in sorted(c["files"]):
                    claimed_files.add(rel)
                    diffs.append(diff_single_file(repo, difft_cmd, lhs_ref, c["sha"], rel, c["files"][rel], gh_base, commit_sha=c["sha"]))
        step_diffs[s.id] = diffs
        step_meta[s.id] = {
            "binding": "commit",
            "commits": [{"sha": c["sha"][:7], "subject": c["subject"]} for c in sc],
        }

    # Second pass: path-fallback for steps with no tagged commits
    for s in plan.steps:
        if s.id in step_diffs:
            continue
        diffs = []
        for rel in sorted(all_changed):
            if rel in claimed_files:
                continue
            if any(path_matches_target(rel, t.relpath) for t in s.targets):
                claimed_files.add(rel)
                ct = all_changed[rel]
                lhs_ref = None if ct == "A" and head_rev == "WORKTREE" and read_file_bytes(repo, base_rev, rel) is None else base_rev
                rhs_ref = None if ct == "D" else head_rev
                diffs.append(diff_single_file(repo, difft_cmd, lhs_ref, rhs_ref, rel, ct, gh_base, commit_sha=head_sha if head_rev != "WORKTREE" else None))
        step_diffs[s.id] = diffs
        step_meta[s.id] = {"binding": "path", "commits": []}

    # Untouched planned targets
    for s in plan.steps:
        touched_paths = {d["relpath"] for d in step_diffs.get(s.id, [])}
        untouched = [
            t.relpath
            for t in s.targets
            if not t.relpath.startswith("<")
            and not any(path_matches_target(tp, t.relpath) for tp in touched_paths)
            and not any(path_matches_target(cp, t.relpath) for cp in all_changed)
        ]
        step_meta[s.id]["untouched"] = untouched
        # Expand step layers to include actually diffed files too
        all_layers = {t.layer for t in s.targets} | {d["layer"] for d in step_diffs.get(s.id, [])}
        s.layers = [l for l in SRES_LAYERS if l in all_layers]

    # Scope drift: changed files unclaimed by any step
    drift: list[dict[str, Any]] = []
    for rel in sorted(all_changed):
        if rel in claimed_files:
            continue
        ct = all_changed[rel]
        lhs_ref = None if ct == "A" and head_rev == "WORKTREE" and read_file_bytes(repo, base_rev, rel) is None else base_rev
        rhs_ref = None if ct == "D" else head_rev
        drift.append(diff_single_file(repo, difft_cmd, lhs_ref, rhs_ref, rel, ct, gh_base, commit_sha=head_sha if head_rev != "WORKTREE" else None))

    total_added = sum(d["added"] for ds in step_diffs.values() for d in ds) + sum(d["added"] for d in drift)
    total_removed = sum(d["removed"] for ds in step_diffs.values() for d in ds) + sum(d["removed"] for d in drift)
    planned_unique = {t.relpath for s in plan.steps for t in s.targets}

    return {
        "base": base_rev,
        "head": head_rev,
        "bindingMode": "commit-tagged" if any_tagged else "path-fallback",
        "totalFiles": len(all_changed),
        "plannedFiles": len(planned_unique),
        "driftFiles": len(drift),
        "totalAdded": total_added,
        "totalRemoved": total_removed,
        "stepDiffs": step_diffs,
        "stepMeta": step_meta,
        "drift": drift,
        "commits": [{"sha": c["sha"][:7], "subject": c["subject"]} for c in commits],
    }


def json_safe_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>__PAGE_TITLE__</title>
  <script src="__TAILWIND_CDN__"></script>
  <style>
    body { font-size: 13px; }
    .diff-grid { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 12px; line-height: 1.45; }
    .diff-line-add { background: color-mix(in srgb, var(--success) 12%, transparent); }
    .diff-line-del { background: color-mix(in srgb, var(--error) 12%, transparent); }
    .diff-tok-add { background: color-mix(in srgb, var(--success) 30%, transparent); border-radius: 2px; }
    .diff-tok-del { background: color-mix(in srgb, var(--error) 30%, transparent); border-radius: 2px; }
    .peek-focus { background: color-mix(in srgb, var(--primary) 14%, transparent); }
    .badge-core { background: color-mix(in srgb, var(--primary) 16%, transparent); color: var(--primary); }
    .badge-risk { background: color-mix(in srgb, var(--error) 16%, transparent); color: var(--error); }
    .badge-test { background: color-mix(in srgb, var(--success) 16%, transparent); color: var(--success); }
    .badge-mech { background: color-mix(in srgb, var(--muted-foreground) 16%, transparent); color: var(--muted-foreground); }
    .badge-warn { background: color-mix(in srgb, var(--warning) 18%, transparent); color: var(--warning); }
    .layer-active { background: var(--primary); color: var(--primary-foreground); border-color: var(--primary); }
    details > summary { list-style: none; cursor: pointer; }
    details > summary::-webkit-details-marker { display: none; }
    details[open] > summary .chev { transform: rotate(90deg); }
    .chev { transition: transform 120ms ease; display: inline-block; }
    .sticky-top { position: sticky; top: 0; z-index: 30; backdrop-filter: blur(8px); background: color-mix(in srgb, var(--background) 92%, transparent); }
    .sticky-bot { position: sticky; bottom: 0; z-index: 30; backdrop-filter: blur(8px); background: color-mix(in srgb, var(--card) 94%, transparent); }
    .hl-keyword { font-weight: 600; }
    .hl-comment { opacity: 0.72; font-style: italic; }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased m-0 p-0">
  <div id="app" class="max-w-6xl mx-auto pb-24"></div>
  <script id="plan-data" type="application/json">__PLAN_JSON__</script>
  <script>
  (function () {
    const data = JSON.parse(document.getElementById("plan-data").textContent);
    const state = {
      attention: "focus",
      layer: null,
      diffView: window.innerWidth < 768 ? "unified" : "split",
      verdict: "approve",
      flipped: {}, // decisionId -> true
      notes: {},   // key -> text
      editingNote: null,
      modalOpen: false,
      feedbackText: ""
    };

    const app = document.getElementById("app");
    function esc(s) {
      return String(s ?? "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }
    function el(tag, attrs, htmlStr) {
      const n = document.createElement(tag);
      if (attrs) for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined && v !== false) n.setAttribute(k, v === true ? "" : String(v));
      }
      if (htmlStr !== undefined) n.innerHTML = htmlStr;
      return n;
    }

    function inlineMd(s) {
      let out = esc(s);
      out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, url) => {
        if (/^https?:\/\//.test(url)) return `<a href="${url}" target="_blank" rel="noopener" class="underline text-[var(--link)]">${label}</a>`;
        return `<code class="px-1 py-0.5 rounded bg-[var(--secondary)] text-[var(--code-foreground)] text-xs font-mono">${label}</code>`;
      });
      out = out.replace(/\*\*([^*]+)\*\*/g, "<strong class='font-semibold'>$1</strong>");
      out = out.replace(/`([^`]+)`/g, "<code class='px-1 py-0.5 rounded bg-[var(--secondary)] text-[var(--code-foreground)] text-xs font-mono'>$1</code>");
      return out;
    }

    function tagBadge(tag) {
      const t = tag.toLowerCase();
      let cls = "badge-mech";
      if (t.includes("core")) cls = "badge-core";
      else if (t.includes("risk")) cls = "badge-risk";
      else if (t.includes("test")) cls = "badge-test";
      return `<span class="px-1.5 py-0.5 rounded text-xs font-medium whitespace-nowrap ${cls}">${esc(tag)}</span>`;
    }

    function stepHasAttention(step) {
      const tags = (step.tags || []).map(t => t.toLowerCase());
      const hasCoreOrRisk = tags.some(t => t.includes("core") || t.includes("risk"));
      const hasDev = Boolean(step.deviation);
      const sm = data.review ? (data.review.stepMeta[step.id] || {}) : {};
      const hasUntouched = (sm.untouched || []).length > 0;
      if (state.attention === "all") return true;
      if (state.attention === "tests") return tags.some(t => t.includes("test"));
      if (state.attention === "drift") return hasDev || hasUntouched;
      return true; // "focus" still lists mechanical steps collapsed
    }

    function stepDefaultOpen(step) {
      const tags = (step.tags || []).map(t => t.toLowerCase());
      if (state.attention === "all") return true;
      if (state.attention === "tests") return tags.some(t => t.includes("test"));
      if (state.attention === "drift") {
        const sm = data.review ? (data.review.stepMeta[step.id] || {}) : {};
        return Boolean(step.deviation) || (sm.untouched || []).length > 0;
      }
      const sm = data.review ? (data.review.stepMeta[step.id] || {}) : {};
      return tags.some(t => t.includes("core") || t.includes("risk")) || Boolean(step.deviation) || (sm.untouched || []).length > 0;
    }

    function stepMatchesLayer(step) {
      if (!state.layer) return true;
      return (step.layers || []).includes(state.layer);
    }

    function copyText(text, btn) {
      const done = () => {
        if (!btn) return;
        const orig = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => { btn.textContent = orig; }, 1200);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
      } else {
        fallbackCopy(text, done);
      }
    }
    function fallbackCopy(text, cb) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch (_) {}
      document.body.removeChild(ta);
      if (cb) cb();
    }

    function renderSegs(segs, tokCls) {
      if (!segs || !segs.length) return "&nbsp;";
      return segs.map(seg => {
        const hlCls = seg.hl === "keyword" ? "hl-keyword" : (seg.hl === "comment" ? "hl-comment" : "");
        const txt = esc(seg.t).replace(/ /g, " ");
        if (seg.c) return `<span class="${tokCls} ${hlCls}">${txt}</span>`;
        return hlCls ? `<span class="${hlCls}">${txt}</span>` : txt;
      }).join("");
    }

    function renderDiffRows(rows) {
      if (!rows || !rows.length) {
        return `<div class="p-3 text-xs text-[var(--muted-foreground)]">No displayable lines.</div>`;
      }
      if (state.diffView === "unified") {
        let out = `<div class="overflow-x-auto diff-grid"><table class="w-full border-collapse">`;
        for (const r of rows) {
          if (r.type === "sep") {
            out += `<tr><td colspan="3" class="px-3 py-1 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">... ${r.skipped} unchanged lines ...</td></tr>`;
            continue;
          }
          if (r.type === "hunk") {
            out += `<tr><td colspan="3" class="px-3 py-1 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">${esc(r.text)}</td></tr>`;
            continue;
          }
          const l = r.lhs, ri = r.rhs;
          const bothSame = l && ri && !l.changed && !ri.changed;
          if (bothSame) {
            out += `<tr><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${l.n}</td><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ri.n}</td><td class="px-2 whitespace-pre">${renderSegs(ri.segs, "")}</td></tr>`;
          } else {
            if (l && (l.changed || !ri)) {
              out += `<tr class="diff-line-del"><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${l.n}</td><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">-</td><td class="px-2 whitespace-pre">${renderSegs(l.segs, "diff-tok-del")}</td></tr>`;
            }
            if (ri && (ri.changed || !l)) {
              out += `<tr class="diff-line-add"><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">+</td><td class="w-10 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ri.n}</td><td class="px-2 whitespace-pre">${renderSegs(ri.segs, "diff-tok-add")}</td></tr>`;
            }
          }
        }
        return out + `</table></div>`;
      }
      // Split view
      let out = `<div class="overflow-x-auto diff-grid"><table class="w-full border-collapse table-fixed">`;
      for (const r of rows) {
        if (r.type === "sep") {
          out += `<tr><td colspan="4" class="px-3 py-1 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">... ${r.skipped} unchanged lines ...</td></tr>`;
          continue;
        }
        if (r.type === "hunk") {
          out += `<tr><td colspan="4" class="px-3 py-1 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">${esc(r.text)}</td></tr>`;
          continue;
        }
        const l = r.lhs, ri = r.rhs;
        const lCls = l && l.changed ? "diff-line-del" : "";
        const rCls = ri && ri.changed ? "diff-line-add" : "";
        out += `<tr>
          <td class="w-10 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)] ${lCls}">${l ? l.n : ""}</td>
          <td class="w-[calc(50%-2.5rem)] px-2 whitespace-pre-wrap break-words align-top border-r border-[var(--border)] ${lCls}">${l ? renderSegs(l.segs, "diff-tok-del") : ""}</td>
          <td class="w-10 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)] ${rCls}">${ri ? ri.n : ""}</td>
          <td class="w-[calc(50%-2.5rem)] px-2 whitespace-pre-wrap break-words align-top ${rCls}">${ri ? renderSegs(ri.segs, "diff-tok-add") : ""}</td>
        </tr>`;
      }
      return out + `</table></div>`;
    }

    function renderDiffCard(d, notePrefix, openDefault) {
      const noteKey = `${notePrefix}:${d.relpath}`;
      const hasNote = Boolean(state.notes[noteKey]);
      const ctBadge = d.changeType === "A"
        ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-test">A</span>`
        : d.changeType === "D"
        ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-risk">D</span>`
        : `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-core">M</span>`;
      let kindBadge = "";
      if (d.kind === "ast_unchanged") kindBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">AST unchanged</span>`;
      else if (d.kind === "binary") kindBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Binary</span>`;
      else if (d.kind === "unified") kindBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">Unified fallback</span>`;
      else kindBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-core">${esc(d.language || "AST")}</span>`;

      let bodyHtml = "";
      if (d.kind === "binary") {
        bodyHtml = `<div class="p-3 text-xs text-[var(--muted-foreground)]">Binary asset: ${d.lhsBytes} B → ${d.rhsBytes} B (${d.rhsBytes - d.lhsBytes >= 0 ? "+" : ""}${d.rhsBytes - d.lhsBytes} B)</div>`;
      } else if (d.kind === "ast_unchanged") {
        bodyHtml = `<div class="p-3 text-xs text-[var(--muted-foreground)] space-y-2">
          <div>Formatting/whitespace only — syntax tree unchanged.</div>
          ${d.rawUnified && d.rawUnified.length ? `<details class="border border-[var(--border)] rounded"><summary class="px-2 py-1 text-xs font-medium bg-[var(--sidebar)]"><span class="chev mr-1">▸</span>Show raw whitespace diff (+${d.added} -${d.removed})</summary>${renderDiffRows(d.rawUnified)}</details>` : ""}
        </div>`;
      } else {
        bodyHtml = renderDiffRows(d.rows);
      }

      const noteHtml = state.editingNote === noteKey
        ? `<div class="p-2 border-t border-[var(--border)] bg-[var(--sidebar)] flex gap-2">
             <input type="text" data-note-input="${esc(noteKey)}" value="${esc(state.notes[noteKey] || "")}" placeholder="Review note for ${esc(d.relpath)}..." class="flex-1 min-w-0 px-2 py-1 text-xs rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]" />
             <button data-note-save="${esc(noteKey)}" class="px-2.5 py-1 text-xs rounded bg-[var(--primary)] text-[var(--primary-foreground)] font-medium">Save</button>
           </div>`
        : hasNote
        ? `<div class="px-3 py-1.5 border-t border-[var(--border)] text-xs bg-[var(--accent)] flex items-center justify-between gap-2">
             <span><strong>Note:</strong> ${esc(state.notes[noteKey])}</span>
             <button data-note-edit="${esc(noteKey)}" class="text-[var(--link)] underline">Edit</button>
           </div>`
        : "";

      return `<details class="border border-[var(--border)] rounded-md bg-[var(--background)] overflow-hidden" ${openDefault ? "open" : ""}>
        <summary class="px-3 py-2 bg-[var(--sidebar)] flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
          <div class="flex items-center gap-2 min-w-0">
            <span class="chev text-[var(--muted-foreground)]">▸</span>
            ${ctBadge}
            <code class="text-xs font-mono truncate">${esc(d.relpath)}</code>
            ${kindBadge}
            <span class="px-1.5 py-0.5 rounded text-xs badge-mech">${esc(d.layer)}</span>
            ${d.commit ? `<span class="text-xs font-mono text-[var(--muted-foreground)]">${esc(d.commit)}</span>` : ""}
          </div>
          <div class="flex items-center gap-2 text-xs shrink-0">
            ${d.kind !== "binary" ? `<span class="font-mono text-[var(--success)]">+${d.added}</span><span class="font-mono text-[var(--error)]">-${d.removed}</span>` : ""}
            <button type="button" data-copy="${esc(d.relpath)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Copy</button>
            ${d.ghUrl ? `<a href="${esc(d.ghUrl)}" target="_blank" rel="noopener" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)]">GitHub</a>` : ""}
            <button type="button" data-note-edit="${esc(noteKey)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">${hasNote ? "Edit Note" : "+ Note"}</button>
          </div>
        </summary>
        ${bodyHtml}
        ${noteHtml}
      </details>`;
    }

    function renderPeekCard(p) {
      let badge = `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">${esc(p.layer)}</span>`;
      if (p.status === "new") badge += ` <span class="px-1.5 py-0.5 rounded text-xs badge-test">New File</span>`;
      else if (p.status === "missing") badge += ` <span class="px-1.5 py-0.5 rounded text-xs badge-warn">Not on disk</span>`;
      else if (p.status === "binary") badge += ` <span class="px-1.5 py-0.5 rounded text-xs badge-warn">Binary (${p.sizeBytes} B)</span>`;

      let bodyHtml = "";
      if (p.status === "ok" && p.lines.length) {
        bodyHtml = `<div class="overflow-x-auto diff-grid"><table class="w-full border-collapse">` +
          p.lines.map(ln => `<tr class="${ln.focus ? "peek-focus" : ""}">
            <td class="w-12 px-2 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ln.n}</td>
            <td class="px-2 whitespace-pre">${esc(ln.text)}</td>
          </tr>`).join("") +
          `</table>${p.truncated ? `<div class="px-3 py-1 text-xs text-[var(--muted-foreground)] border-t border-[var(--border)]">Showing lines ${p.startLine}–${p.endLine} of ${p.totalLines}</div>` : ""}</div>`;
      } else {
        bodyHtml = `<div class="px-3 py-2 text-xs text-[var(--muted-foreground)]">${p.status === "new" ? "New file to be created." : "No source preview available."}</div>`;
      }
      return `<details class="border border-[var(--border)] rounded-md bg-[var(--background)] overflow-hidden">
        <summary class="px-3 py-1.5 bg-[var(--sidebar)] flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
          <div class="flex items-center gap-2 min-w-0">
            <span class="chev text-[var(--muted-foreground)]">▸</span>
            <code class="text-xs font-mono truncate">${esc(p.copyLoc)}</code>
            ${badge}
          </div>
          <div class="flex items-center gap-1.5 text-xs shrink-0">
            <button type="button" data-copy="${esc(p.copyLoc)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Copy path</button>
            ${p.ghUrl ? `<a href="${esc(p.ghUrl)}" target="_blank" rel="noopener" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)]">GitHub</a>` : ""}
          </div>
        </summary>
        ${bodyHtml}
      </details>`;
    }

    function buildFeedbackMarkdown() {
      const lines = [`**Review (${data.mode.toUpperCase()}): ${data.plan.title}**`, `- Verdict: ${state.verdict === "approve" ? "Approve" : "Request Changes"}`];
      const flips = data.plan.decisions.filter(d => state.flipped[d.id]);
      if (flips.length) {
        lines.push("- Decisions to flip:");
        for (const d of flips) lines.push(`  - Flip **${d.id}** (${d.title}) → Alternative: ${d.alternative}`);
      } else if (data.plan.decisions.length && data.mode === "plan") {
        lines.push("- Decisions: Keep all recommended defaults");
      }
      const noteKeys = Object.keys(state.notes).filter(k => state.notes[k].trim());
      if (noteKeys.length) {
        lines.push("- Notes:");
        for (const k of noteKeys) lines.push(`  - \`${k}\`: ${state.notes[k].trim()}`);
      }
      return lines.join("\n");
    }

    function render() {
      const isReview = data.mode === "review";
      const rev = data.review || {};
      const plan = data.plan;

      // Layer counts across steps (+ drift in review mode)
      const layerCounts = {};
      for (const l of data.layers) layerCounts[l] = 0;
      for (const s of plan.steps) {
        for (const l of (s.layers || [])) layerCounts[l] = (layerCounts[l] || 0) + 1;
      }
      if (isReview) {
        for (const d of (rev.drift || [])) {
          layerCounts[d.layer] = (layerCounts[d.layer] || 0) + 1;
        }
      }

      const verify = data.verify || {};
      let verifyBadge = "";
      if (isReview && verify.status) {
        const cls = verify.status === "pass" ? "badge-test" : verify.status === "fail" ? "badge-risk" : "badge-warn";
        verifyBadge = `<span class="px-2 py-0.5 rounded text-xs font-medium ${cls}">Verify: ${esc(verify.status.toUpperCase())}${verify.cmd ? " · " + esc(verify.cmd) : ""}</span>`;
      }

      const headerMetrics = isReview
        ? `${rev.totalFiles} files (${rev.plannedFiles} planned · ${rev.driftFiles} drift) · <span class="text-[var(--success)] font-mono">+${rev.totalAdded}</span> <span class="text-[var(--error)] font-mono">-${rev.totalRemoved}</span> · ${esc(rev.bindingMode)}`
        : `${plan.steps.length} steps · ${plan.decisions.length} decisions`;

      const attentionPills = [
        ["focus", "Focus: Core & Risks"],
        ["all", "All"],
        ["tests", "Tests"],
        ...(isReview ? [["drift", "Deviations & Drift"]] : [])
      ].map(([id, label]) => {
        const active = state.attention === id;
        return `<button data-attention="${id}" class="px-2.5 py-1 rounded text-xs font-medium border whitespace-nowrap ${active ? "layer-active" : "border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] hover:bg-[var(--accent)]"}">${esc(label)}</button>`;
      }).join("");

      const layerStrip = data.layers.map(l => {
        const c = layerCounts[l] || 0;
        const active = state.layer === l;
        const emptyCls = c === 0 && !active ? "opacity-45" : "";
        return `<button data-layer="${esc(l)}" class="px-2 py-1 rounded border text-xs whitespace-nowrap flex items-center gap-1.5 ${active ? "layer-active" : "border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]"} ${emptyCls}">
          <span>${esc(l)}</span><span class="font-mono opacity-80">${c}</span>
        </button>`;
      }).join("");

      const deltaHtml = plan.deltaBullets && plan.deltaBullets.length
        ? `<div class="p-3 rounded-lg border border-[var(--border)] bg-[var(--card)] space-y-1">
             <div class="text-xs font-semibold text-[var(--primary)]">${esc(plan.deltaTitle || "Changed since previous revision")}</div>
             <ul class="list-disc pl-5 text-xs space-y-0.5 text-[var(--foreground)]">${plan.deltaBullets.map(b => `<li>${inlineMd(b)}</li>`).join("")}</ul>
           </div>`
        : "";

      const metaRows = Object.entries(plan.meta || {}).map(([k, v]) =>
        `<div class="grid grid-cols-1 sm:grid-cols-[120px_1fr] gap-1 text-xs">
           <div class="font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">${esc(k)}</div>
           <div class="min-w-0">${inlineMd(v)}</div>
         </div>`
      ).join("");

      const decisionsHtml = plan.decisions && plan.decisions.length
        ? `<div class="space-y-2">
             <div class="text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">Decisions</div>
             <div class="grid grid-cols-1 gap-2">
               ${plan.decisions.map(d => {
                 const flipped = Boolean(state.flipped[d.id]);
                 return `<div class="p-3 rounded-lg border ${flipped ? "border-[var(--warning)]" : "border-[var(--card-border)]"} bg-[var(--card)] space-y-2">
                   <div class="flex flex-wrap items-start justify-between gap-2">
                     <div class="min-w-0">
                       <span class="px-1.5 py-0.5 rounded text-xs font-mono font-semibold badge-core mr-1.5">${esc(d.id)}</span>
                       <span class="font-semibold text-sm">${esc(d.title)}</span>
                     </div>
                     <div class="flex items-center gap-1 text-xs shrink-0">
                       <button data-flip="${esc(d.id)}" data-val="0" class="px-2 py-0.5 rounded border ${!flipped ? "layer-active" : "border-[var(--border)] bg-[var(--background)]"}">Keep Default</button>
                       <button data-flip="${esc(d.id)}" data-val="1" class="px-2 py-0.5 rounded border ${flipped ? "border-[var(--warning)] badge-warn font-medium" : "border-[var(--border)] bg-[var(--background)]"}">Flip to Alt</button>
                     </div>
                   </div>
                   <div class="text-xs"><strong>Planned:</strong> ${inlineMd(d.default)}</div>
                   ${d.alternative ? `<details class="text-xs"><summary class="text-[var(--muted-foreground)] hover:text-[var(--foreground)]"><span class="chev mr-1">▸</span>Alternative & Flip Impact</summary><div class="mt-1 pl-4 text-[var(--muted-foreground)]">${inlineMd(d.alternative)}</div></details>` : ""}
                 </div>`;
               }).join("")}
             </div>
           </div>`
        : "";

      const driftList = isReview ? (rev.drift || []).filter(d => !state.layer || d.layer === state.layer) : [];
      const driftHtml = isReview && driftList.length
        ? `<div class="p-3 rounded-lg border border-[var(--warning)] bg-[var(--card)] space-y-2">
             <div class="flex flex-wrap items-center justify-between gap-2">
               <div class="flex items-center gap-2">
                 <span class="px-2 py-0.5 rounded text-xs font-semibold badge-warn">Unplanned / Scope Drift</span>
                 <span class="text-xs text-[var(--muted-foreground)]">${driftList.length} modified file(s) not claimed by any L1 step</span>
               </div>
             </div>
             <div class="space-y-2">${driftList.map(d => renderDiffCard(d, "drift", false)).join("")}</div>
           </div>`
        : "";

      const visibleSteps = plan.steps.filter(s => stepMatchesLayer(s) && stepHasAttention(s));
      const stepsHtml = visibleSteps.map(step => {
        const open = stepDefaultOpen(step);
        const sm = isReview ? (rev.stepMeta[step.id] || {}) : {};
        const diffs = isReview ? (rev.stepDiffs[step.id] || []) : [];
        const peeks = !isReview ? (data.peeks[step.id] || []) : [];
        const sAdd = diffs.reduce((a, d) => a + (d.added || 0), 0);
        const sDel = diffs.reduce((a, d) => a + (d.removed || 0), 0);
        const noteKey = `step:${step.id}`;
        const hasNote = Boolean(state.notes[noteKey]);
        const untouched = sm.untouched || [];

        const commitPills = (sm.commits || []).map(c =>
          `<span class="px-1.5 py-0.5 rounded text-xs font-mono bg-[var(--secondary)] text-[var(--code-foreground)]" title="${esc(c.subject)}">${esc(c.sha)}</span>`
        ).join("");

        const innerList = isReview
          ? (diffs.length ? diffs.map(d => renderDiffCard(d, step.id, false)).join("") : `<div class="text-xs text-[var(--muted-foreground)]">No matched diffs for this step.</div>`)
          : peeks.map(renderPeekCard).join("");

        const noteBlock = state.editingNote === noteKey
          ? `<div class="flex gap-2 pt-2">
               <input type="text" data-note-input="${esc(noteKey)}" value="${esc(state.notes[noteKey] || "")}" placeholder="Feedback for ${esc(step.id)}..." class="flex-1 min-w-0 px-2 py-1 text-xs rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]" />
               <button data-note-save="${esc(noteKey)}" class="px-2.5 py-1 text-xs rounded bg-[var(--primary)] text-[var(--primary-foreground)] font-medium">Save</button>
             </div>`
          : hasNote
          ? `<div class="px-2.5 py-1.5 rounded bg-[var(--accent)] text-xs flex items-center justify-between gap-2">
               <span><strong>Note:</strong> ${esc(state.notes[noteKey])}</span>
               <button data-note-edit="${esc(noteKey)}" class="text-[var(--link)] underline">Edit</button>
             </div>`
          : "";

        return `<details data-step-card="${esc(step.id)}" class="rounded-lg border border-[var(--card-border)] bg-[var(--card)] overflow-hidden" ${open ? "open" : ""}>
          <summary class="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
            <div class="flex flex-wrap items-center gap-2 min-w-0">
              <span class="chev text-[var(--muted-foreground)]">▸</span>
              <span class="text-xs font-mono text-[var(--muted-foreground)]">#${esc(step.id)}</span>
              <span class="font-semibold text-sm">${esc(step.title)}</span>
              ${(step.tags || []).map(tagBadge).join("")}
              ${step.deviation ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Deviation</span>` : ""}
              ${untouched.length ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Untouched (${untouched.length})</span>` : ""}
              ${commitPills}
            </div>
            <div class="flex items-center gap-2 text-xs shrink-0">
              ${isReview ? `<span class="font-mono text-[var(--success)]">+${sAdd}</span><span class="font-mono text-[var(--error)]">-${sDel}</span><span class="text-[var(--muted-foreground)]">${diffs.length} file(s)</span>` : `<span class="text-[var(--muted-foreground)]">${peeks.length} target(s)</span>`}
              <button type="button" data-note-edit="${esc(noteKey)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--background)] hover:bg-[var(--accent)]">${hasNote ? "Edit Note" : "+ Note"}</button>
            </div>
          </summary>
          <div class="px-4 pb-3.5 pt-2 border-t border-[var(--card-border)] space-y-2.5">
            ${step.bullets.length ? `<ul class="list-disc pl-5 text-xs space-y-1">${step.bullets.map(b => `<li>${inlineMd(b)}</li>`).join("")}</ul>` : ""}
            ${step.risk ? `<div class="px-2.5 py-1.5 rounded text-xs badge-risk"><strong>Risk:</strong> ${inlineMd(step.risk)}</div>` : ""}
            ${step.deviation ? `<div class="px-2.5 py-1.5 rounded text-xs badge-warn"><strong>Deviation:</strong> ${inlineMd(step.deviation)}</div>` : ""}
            ${untouched.length ? `<div class="px-2.5 py-1.5 rounded text-xs badge-warn"><strong>Planned but Untouched:</strong> ${untouched.map(u => `<code class="font-mono">${esc(u)}</code>`).join(", ")}</div>` : ""}
            ${noteBlock}
            <div class="space-y-1.5 pt-1">${innerList}</div>
          </div>
        </details>`;
      }).join("");

      const flipCount = Object.values(state.flipped).filter(Boolean).length;
      const noteCount = Object.values(state.notes).filter(v => v && v.trim()).length;

      app.innerHTML = `
        <header class="sticky-top border-b border-[var(--card-border)] px-4 py-3 space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2 min-w-0">
              <span class="px-2 py-0.5 rounded text-xs font-bold ${isReview ? "badge-test" : "badge-core"}">${isReview ? "REVIEW" : "PLAN"}</span>
              <h1 class="text-base font-bold truncate">${esc(plan.title)}</h1>
              <span class="px-2 py-0.5 rounded text-xs bg-[var(--secondary)] text-[var(--muted-foreground)] font-mono">${esc(data.engine)}</span>
              ${verifyBadge}
            </div>
            <div class="text-xs text-[var(--muted-foreground)]">${headerMetrics}</div>
          </div>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">${attentionPills}</div>
            <div class="flex items-center gap-1.5 text-xs">
              ${isReview ? `<button data-diffview="split" class="px-2 py-1 rounded border ${state.diffView === "split" ? "layer-active" : "border-[var(--border)] bg-[var(--card)]"}">Split</button>
              <button data-diffview="unified" class="px-2 py-1 rounded border ${state.diffView === "unified" ? "layer-active" : "border-[var(--border)] bg-[var(--card)]"}">Unified</button>` : ""}
              <button data-expand="1" class="px-2 py-1 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Expand All</button>
              <button data-expand="0" class="px-2 py-1 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Collapse All</button>
            </div>
          </div>
          <div class="flex items-center gap-1.5 overflow-x-auto pb-0.5">${layerStrip}</div>
        </header>

        <main class="px-4 py-4 space-y-4">
          ${deltaHtml}
          <section class="p-3.5 rounded-lg border border-[var(--card-border)] bg-[var(--card)] space-y-2">
            <div class="text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">L0 · Review Header</div>
            <div class="space-y-1.5">${metaRows}</div>
          </section>
          ${decisionsHtml}
          ${driftHtml}
          <section class="space-y-2.5">
            <div class="text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">L1 · Semantic Steps ${state.layer ? `· Filtered: ${esc(state.layer)}` : ""}</div>
            ${stepsHtml || `<div class="p-4 rounded border border-[var(--border)] text-xs text-[var(--muted-foreground)]">No steps match the current filter.</div>`}
          </section>
        </main>

        <footer class="sticky-bot border-t border-[var(--card-border)] px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2 text-xs">
            <button data-verdict="approve" class="px-2.5 py-1 rounded border font-medium ${state.verdict === "approve" ? "badge-test border-[var(--success)]" : "border-[var(--border)] bg-[var(--background)]"}">Approve</button>
            <button data-verdict="changes" class="px-2.5 py-1 rounded border font-medium ${state.verdict === "changes" ? "badge-risk border-[var(--error)]" : "border-[var(--border)] bg-[var(--background)]"}">Request Changes</button>
            <span class="text-[var(--muted-foreground)]">${flipCount} flipped · ${noteCount} note(s)</span>
          </div>
          <button id="copy-feedback-btn" class="px-3 py-1.5 rounded text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]">Copy Feedback for Chat</button>
        </footer>

        ${state.modalOpen ? `<div class="fixed inset-0 z-50 flex items-center justify-center p-4" style="background: color-mix(in srgb, var(--background) 80%, transparent);">
          <div class="w-full max-w-lg rounded-lg border border-[var(--border)] bg-[var(--card)] p-4 space-y-3">
            <div class="flex items-center justify-between">
              <span class="font-semibold text-sm">Review Feedback (Markdown)</span>
              <button id="close-modal-btn" class="text-xs px-2 py-0.5 rounded border border-[var(--border)]">Close</button>
            </div>
            <textarea id="feedback-ta" rows="8" class="w-full p-2 text-xs font-mono rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]">${esc(state.feedbackText)}</textarea>
            <div class="text-xs text-[var(--muted-foreground)]">Copied if clipboard access was permitted; otherwise copy from the selected text above.</div>
          </div>
        </div>` : ""}
      `;

      // Bind handlers
      app.querySelectorAll("[data-attention]").forEach(btn => btn.addEventListener("click", () => {
        state.attention = btn.getAttribute("data-attention"); render();
      }));
      app.querySelectorAll("[data-layer]").forEach(btn => btn.addEventListener("click", () => {
        const l = btn.getAttribute("data-layer");
        state.layer = state.layer === l ? null : l; render();
      }));
      app.querySelectorAll("[data-diffview]").forEach(btn => btn.addEventListener("click", () => {
        state.diffView = btn.getAttribute("data-diffview"); render();
      }));
      app.querySelectorAll("[data-expand]").forEach(btn => btn.addEventListener("click", () => {
        const open = btn.getAttribute("data-expand") === "1";
        app.querySelectorAll("main details").forEach(d => { d.open = open; });
      }));
      app.querySelectorAll("[data-flip]").forEach(btn => btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-flip");
        const val = btn.getAttribute("data-val") === "1";
        state.flipped[id] = val;
        if (val) state.verdict = "changes";
        render();
      }));
      app.querySelectorAll("[data-verdict]").forEach(btn => btn.addEventListener("click", () => {
        state.verdict = btn.getAttribute("data-verdict"); render();
      }));
      app.querySelectorAll("[data-copy]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        copyText(btn.getAttribute("data-copy"), btn);
      }));
      app.querySelectorAll("[data-note-edit]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        state.editingNote = btn.getAttribute("data-note-edit"); render();
        const inp = app.querySelector("[data-note-input]");
        if (inp) inp.focus();
      }));
      app.querySelectorAll("[data-note-save]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        const key = btn.getAttribute("data-note-save");
        const inp = app.querySelector(`[data-note-input="${CSS.escape(key)}"]`);
        if (inp) state.notes[key] = inp.value;
        state.editingNote = null; render();
      }));
      const cf = document.getElementById("copy-feedback-btn");
      if (cf) cf.addEventListener("click", () => {
        state.feedbackText = buildFeedbackMarkdown();
        copyText(state.feedbackText, cf);
        state.modalOpen = true;
        render();
        const ta = document.getElementById("feedback-ta");
        if (ta) ta.select();
      });
      const cm = document.getElementById("close-modal-btn");
      if (cm) cm.addEventListener("click", () => { state.modalOpen = false; render(); });
    }
    render();
  })();
  </script>
</body>
</html>
"""


def render_html(payload: dict[str, Any]) -> str:
    title = html.escape(f"{payload['mode'].upper()} · {payload['plan']['title']}")
    return (
        HTML_TEMPLATE.replace("__PAGE_TITLE__", title)
        .replace("__TAILWIND_CDN__", TAILWIND_CDN)
        .replace("__PLAN_JSON__", json_safe_for_script(payload))
    )


def plan_to_dict(plan: ParsedPlan) -> dict[str, Any]:
    return {
        "title": plan.title,
        "deltaTitle": plan.delta_title,
        "deltaBullets": plan.delta_bullets,
        "meta": plan.meta,
        "decisions": [
            {"id": d.id, "title": d.title, "default": d.default, "alternative": d.alternative}
            for d in plan.decisions
        ],
        "steps": [
            {
                "num": s.num,
                "id": s.id,
                "title": s.title,
                "tags": s.tags,
                "bullets": s.bullets,
                "risk": s.risk,
                "deviation": s.deviation,
                "commitHint": s.commit_hint,
                "layers": s.layers,
                "targets": [
                    {
                        "label": t.label,
                        "relpath": t.relpath,
                        "startLine": t.start_line,
                        "endLine": t.end_line,
                        "isNew": t.is_new,
                        "layer": t.layer,
                    }
                    for t in s.targets
                ],
            }
            for s in plan.steps
        ],
    }


def resolve_default_base(repo: Path) -> str:
    for ref in ("origin/main", "main"):
        if git_rev_parse(repo, ref):
            r = run_cmd(["git", "merge-base", ref, "HEAD"], cwd=repo)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.decode("utf-8", errors="replace").strip()
            return ref
    return "HEAD~1"


def resolve_default_head(repo: Path) -> str:
    r = run_cmd(["git", "status", "--porcelain"], cwd=repo)
    return "WORKTREE" if r.stdout.strip() else "HEAD"


def build_payload(
    plan_path: Path,
    mode: str,
    repo: Path,
    plan_ref: str | None = None,
    base_rev: str | None = None,
    head_rev: str | None = None,
    verify_status: str = "",
    verify_cmd: str = "",
    verify_note: str = "",
) -> dict[str, Any]:
    plan = parse_plan_markdown(plan_path.read_text(encoding="utf-8"), repo)
    gh_base = git_remote_github_base(repo)
    if mode == "plan":
        return {
            "mode": "plan",
            "engine": f"source peeks ({plan_ref or 'worktree'})",
            "layers": SRES_LAYERS,
            "plan": plan_to_dict(plan),
            "peeks": build_peeks(plan, repo, plan_ref, gh_base),
            "verify": {},
        }
    difft_cmd, engine_ver = resolve_difft_cmd(repo)
    base = base_rev or resolve_default_base(repo)
    head = head_rev or resolve_default_head(repo)
    review = build_review_data(plan, repo, base, head, difft_cmd, gh_base)
    return {
        "mode": "review",
        "engine": engine_ver,
        "layers": SRES_LAYERS,
        "plan": plan_to_dict(plan),
        "review": review,
        "verify": {"status": verify_status, "cmd": verify_cmd, "note": verify_note},
    }


def run_self_test() -> int:
    print("Running render_plan_html.py self-tests...")
    with tempfile.TemporaryDirectory(prefix="sres-plan-selftest-") as td:
        repo = Path(td) / "repo"
        repo.mkdir()
        run_cmd(["git", "init", "-b", "main"], cwd=repo, check=True)
        run_cmd(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        run_cmd(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)

        # Initial commit
        (repo / "sres_emulator/src/main_bus").mkdir(parents=True)
        (repo / "sres_emulator/src/common").mkdir(parents=True)
        rs_file = repo / "sres_emulator/src/main_bus/mod.rs"
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    let y = x + 1;\n    y * 2\n}\n", encoding="utf-8")
        fmt_file = repo / "sres_emulator/src/common/fmt.rs"
        fmt_file.write_text("pub fn id(a: u8) -> u8 {\n    a + 1\n}\n", encoding="utf-8")
        bin_file = repo / "asset.bin"
        bin_file.write_bytes(b"\x00\x01\x02\x03")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "base"], cwd=repo, check=True)
        base_sha = git_rev_parse(repo, "HEAD")
        assert base_sha

        # Tagged [step-1] commit modifying rs_file and fmt_file (formatting only)
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    let y = x + 2;\n    let z = y * 3;\n    z\n}\n", encoding="utf-8")
        fmt_file.write_text("pub fn id(a: u8) -> u8 {\n    a+1\n}\n", encoding="utf-8")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "[step-1]: update step logic"], cwd=repo, check=True)

        # Drift commit + binary change
        (repo / "extra.txt").write_text("unplanned </script> <b>tag</b>\n", encoding="utf-8")
        bin_file.write_bytes(b"\x00\x01\x02\x03\x04\x05")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "untagged drift commit"], cwd=repo, check=True)

        # Write plan referencing step-1 + untouched step-2
        plan_md = repo / "plan.md"
        plan_md.write_text(
            f"""# Sample </script> Plan

> [!NOTE]
> **Changed since v1**
> - Narrowed scope to `step`.

## L0 · Review Header

- **Goal**: Verify parser & difft normalization.
- **Non-Goals**: None.
- **Blast Radius**: 2 files.
- **Verification**: `--self-test`

### Decisions

| # | Decision | Planned Default | Rejected Alternative & Flip Impact |
|---|---|---|---|
| **D1** | Binding | **Commit tags** | *Path fallback.* Flip: shared diffs. |

## L1 · Semantic Steps

### Step 1 (`#step-1`): Update bus step `[Core]`
- Now: adds 1 → Change: adds 2 and multiplies by 3.
- **Risk**: Wrap overflow → verified by tests.
- **Targets**: [mod.rs](file://{rs_file}#L1-L4), [fmt.rs](file://{fmt_file}#L1-L3), `sres_emulator/src/main_bus/new.rs` *(new)*

### Step 2 (`#step-2`): Untouched step `[Mechanical]`
- Placeholder step that stays untouched.
- **Targets**: `sres_emulator/src/apu/mod.rs`
""",
            encoding="utf-8",
        )

        # 1. Test parser + plan mode
        plan_payload = build_payload(plan_md, "plan", repo, plan_ref=base_sha)
        p = plan_payload["plan"]
        assert p["deltaBullets"] == ["Narrowed scope to step."], p["deltaBullets"]
        assert len(p["decisions"]) == 1 and p["decisions"][0]["id"] == "D1"
        assert len(p["steps"]) == 2
        assert p["steps"][0]["tags"] == ["Core"]
        assert p["steps"][0]["targets"][2]["isNew"] is True
        assert normalize_relpath(".agents/rules/plan-style.md", repo) == ".agents/rules/plan-style.md"
        assert normalize_relpath(f"file://{repo}/.agents/skills/linear/SKILL.md", repo) == ".agents/skills/linear/SKILL.md"
        assert plan_payload["peeks"]["step-1"][0]["status"] == "ok"
        assert plan_payload["peeks"]["step-1"][2]["status"] == "new"

        # 2. Test synthetic difft JSON normalization (unordered chunks + adjacent span merge)
        syn = {
            "language": "Rust",
            "status": "changed",
            "aligned_lines": [[0, 0], [1, 1]],
            "chunks": [[
                {"rhs": {"line_number": 1, "changes": [{"start": 0, "end": 1, "highlight": "keyword"}, {"start": 1, "end": 2, "highlight": "keyword"}]}},
                {"lhs": {"line_number": 0, "changes": [{"start": 0, "end": 3, "highlight": "normal"}]}},
            ]],
        }
        kind, lang, rows, add_n, del_n = parse_difft_json(syn, ["abc", "def"], ["abc", "xy"])
        assert kind == "difft" and lang == "Rust" and add_n == 1 and del_n == 1
        assert rows[1]["rhs"]["segs"][0] == {"t": "xy", "c": True, "hl": "keyword"}

        # 3. Test review mode (commit binding, AST unchanged, binary, drift, untouched)
        rev_payload = build_payload(plan_md, "review", repo, base_rev=base_sha, head_rev="HEAD", verify_status="pass")
        rev = rev_payload["review"]
        assert rev["bindingMode"] == "commit-tagged", rev["bindingMode"]
        assert rev["stepMeta"]["step-1"]["binding"] == "commit"
        assert rev["stepMeta"]["step-2"]["untouched"] == ["sres_emulator/src/apu/mod.rs"]
        drift_paths = {d["relpath"] for d in rev["drift"]}
        assert drift_paths == {"extra.txt", "asset.bin"}, drift_paths
        bin_entry = next(d for d in rev["drift"] if d["relpath"] == "asset.bin")
        assert bin_entry["kind"] == "binary"
        difft_available = resolve_difft_cmd(repo)[0] is not None
        if difft_available:
            s1_by_path = {d["relpath"]: d for d in rev["stepDiffs"]["step-1"]}
            assert s1_by_path["sres_emulator/src/main_bus/mod.rs"]["kind"] == "difft"
            assert s1_by_path["sres_emulator/src/common/fmt.rs"]["kind"] == "ast_unchanged"
            extra_entry = next(d for d in rev["drift"] if d["relpath"] == "extra.txt")
            assert extra_entry["kind"] == "difft", extra_entry["kind"]

        # 4. Test path-fallback binding (no [step-N] tags)
        run_cmd(["git", "reset", "--hard", base_sha], cwd=repo, check=True)
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    x + 9\n}\n", encoding="utf-8")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "plain untagged commit"], cwd=repo, check=True)
        fb_payload = build_payload(plan_md, "review", repo, base_rev=base_sha, head_rev="HEAD")
        assert fb_payload["review"]["bindingMode"] == "path-fallback"
        assert len(fb_payload["review"]["stepDiffs"]["step-1"]) == 1

        # 5. Test HTML escaping & generative_ui hygiene
        rendered = render_html(rev_payload)
        m = re.search(r'<script id="plan-data" type="application/json">(.*?)</script>', rendered, re.DOTALL)
        assert m is not None
        json_blob = m.group(1)
        assert "</script>" not in json_blob
        assert "\\u003c/script\\u003e" in json_blob
        loaded = json.loads(json_blob)
        assert loaded["plan"]["title"] == "Sample </script> Plan"
        assert ":root" not in rendered
        for forbidden in ("bg-slate-", "text-white", "bg-gray-", "bg-zinc-", "text-black"):
            assert forbidden not in rendered, f"forbidden color class: {forbidden}"
        scripts = re.findall(r'<script[^>]+src="([^"]+)"', rendered)
        assert scripts == [TAILWIND_CDN], f"unexpected external scripts: {scripts}"
        node = shutil.which("node")
        if node:
            js_blocks = re.findall(r"<script>\s*(.*?)\s*</script>", rendered, re.DOTALL)
            assert js_blocks, "missing inline script block"
            js_path = Path(td) / "check.js"
            js_path.write_text("\n".join(js_blocks), encoding="utf-8")
            nr = run_cmd([node, "--check", str(js_path)])
            assert nr.returncode == 0, f"JS syntax error: {nr.stderr.decode('utf-8', errors='replace')}"

    print(f"PASS (difft available: {difft_available})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Render L0+L1 Markdown plan as dual-mode interactive HTML.")
    ap.add_argument("--plan", type=Path, help="Path to Markdown plan file")
    ap.add_argument("--mode", choices=("plan", "review"), default="plan")
    ap.add_argument("--repo", type=Path, help="Git repository root")
    ap.add_argument("--out", help="Output HTML file path, or '-' for stdout")
    ap.add_argument("--plan-ref", help="Optional git revision for source peeks in --mode plan")
    ap.add_argument("--base", help="Base git revision for --mode review")
    ap.add_argument("--head", help="Head git revision or WORKTREE for --mode review")
    ap.add_argument("--verify-status", default="", choices=("", "pass", "fail", "running", "pending"))
    ap.add_argument("--verify-cmd", default="")
    ap.add_argument("--verify-note", default="")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return run_self_test()
    if not args.plan:
        ap.error("--plan is required unless --self-test is given")

    repo = git_root_from(args.repo or Path.cwd())
    payload = build_payload(
        plan_path=args.plan.resolve(),
        mode=args.mode,
        repo=repo,
        plan_ref=args.plan_ref,
        base_rev=args.base,
        head_rev=args.head,
        verify_status=args.verify_status,
        verify_cmd=args.verify_cmd,
        verify_note=args.verify_note,
    )
    out_html = render_html(payload)
    if not args.out or args.out == "-":
        sys.stdout.write(out_html)
    else:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_html, encoding="utf-8")
        print(f"Wrote {out_path} ({len(out_html)} bytes, mode={args.mode}, engine={payload['engine']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
