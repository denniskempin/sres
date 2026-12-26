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
    text = re.sub(r"\[([^\]]+)\]\((?:[^()\s]+|\([^()\s]*\))+\)", r"\1", text)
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


@dataclass
class DecisionOption:
    id: str
    title: str
    summary: str = ""
    recommended: bool = False
    pros: list[str] = field(default_factory=list)
    cons: list[str] = field(default_factory=list)
    flip_impact: str = ""


@dataclass
class Decision:
    id: str
    title: str
    tags: list[str] = field(default_factory=list)
    context: str = ""
    affects: list[str] = field(default_factory=list)
    options: list[DecisionOption] = field(default_factory=list)


@dataclass
class Step:
    num: int
    id: str
    title: str
    tags: list[str] = field(default_factory=list)
    bullets: list[dict[str, Any]] = field(default_factory=list)
    risk: str = ""
    deviation: str = ""
    commit_hint: str = ""
    targets: list[TargetRef] = field(default_factory=list)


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
        r"(?:\[(?P<label>[^\]]+)\]\((?P<url>file://(?:[^()]+|\([^()]*\))+|(?:[^()\s]+|\([^()\s]*\))+)\)|`(?P<bt>[^`]+)`)"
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
            if not bt:
                continue
            if " " in bt and "/" not in bt and "." not in bt:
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
            )
        )
    return targets


def _split_list_items(raw: str) -> list[str]:
    """Split on semicolons only outside backticks and parentheses, preserving inline Markdown."""
    parts: list[str] = []
    buf: list[str] = []
    in_bt = False
    paren_depth = 0
    for ch in raw:
        if ch == "`":
            in_bt = not in_bt
            buf.append(ch)
        elif not in_bt and ch == "(":
            paren_depth += 1
            buf.append(ch)
        elif not in_bt and ch == ")" and paren_depth > 0:
            paren_depth -= 1
            buf.append(ch)
        elif not in_bt and paren_depth == 0 and ch == ";":
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_pipe_row(row: str) -> list[str]:
    """Split a Markdown table row on unescaped '|' outside backticks."""
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_bt = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_bt = not in_bt
            buf.append(ch)
        elif ch == "|" and not in_bt:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _split_option_head(body: str) -> tuple[str, str]:
    body = body.strip()
    m = re.match(r"^\*\*([^*]+)\*\*\s*(?:[—–-]|:)\s*(.+)$", body)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^\*\*([^*]+)\*\*\s*$", body)
    if m:
        return m.group(1).strip(), ""
    m = re.match(r"^([^—–]+?)\s+[—–]\s+(.+)$", body)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return body, ""


def parse_plan_markdown(md_text: str, repo: Path) -> ParsedPlan:
    plan = ParsedPlan()
    lines = md_text.splitlines()
    section = ""
    subsection = ""
    current_step: Step | None = None
    current_decision: Decision | None = None
    current_option: DecisionOption | None = None
    in_delta_quote = False
    decision_rows: list[str] = []

    def finish_option() -> None:
        nonlocal current_option
        if current_decision is not None and current_option is not None:
            current_decision.options.append(current_option)
            current_option = None

    def finish_decision() -> None:
        nonlocal current_decision
        finish_option()
        if current_decision is not None:
            if current_decision.options and not any(o.recommended for o in current_decision.options):
                current_decision.options[0].recommended = True
            plan.decisions.append(current_decision)
            current_decision = None

    def finish_step() -> None:
        nonlocal current_step
        if current_step is not None:
            plan.steps.append(current_step)
            current_step = None

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        if plan.title == "Implementation Plan" and stripped.startswith("# ") and not stripped.startswith("## "):
            plan.title = strip_md_inline(stripped[2:].strip())
            continue

        if section == "":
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
                    plan.delta_bullets.append(q[2:].strip())
                    continue
                if in_delta_quote and not q:
                    continue
            elif in_delta_quote:
                in_delta_quote = False
        elif in_delta_quote:
            in_delta_quote = False

        if stripped.startswith("## "):
            finish_decision()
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
            finish_decision()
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
            if stripped.startswith("#### "):
                finish_decision()
                dh = stripped[5:].strip()
                dm = re.match(r"^(D\d+)\s*(?::|—|–|-)\s*(.+)$", dh, re.IGNORECASE)
                if dm:
                    did = dm.group(1).upper()
                    drest = dm.group(2).strip()
                else:
                    did = f"D{len(plan.decisions) + 1}"
                    drest = dh
                dtags: list[str] = []
                while True:
                    tm = re.search(r"\s*`?\[([A-Za-z][A-Za-z0-9 _/-]*)\]`?\s*$", drest)
                    if not tm:
                        break
                    dtags.insert(0, tm.group(1).strip())
                    drest = drest[: tm.start()].strip()
                current_decision = Decision(
                    id=did,
                    title=strip_md_inline(drest),
                    tags=dtags,
                )
                continue

            if current_decision is not None:
                is_indented = len(line) - len(line.lstrip()) >= 2
                om = (
                    re.match(r"^[-*]\s+\*\*Option\s+([A-Za-z0-9]+)(?:\s*\(([^)]*)\))?\*\*\s*:\s*(.+)$", stripped, re.IGNORECASE)
                    if not is_indented
                    else None
                )
                if om:
                    finish_option()
                    oid = om.group(1).upper()
                    qual = (om.group(2) or "").lower()
                    is_rec = "recommend" in qual or "default" in qual
                    otitle, osummary = _split_option_head(om.group(3))
                    current_option = DecisionOption(
                        id=oid,
                        title=otitle,
                        summary=osummary,
                        recommended=is_rec,
                    )
                    continue

                if is_indented and current_option is not None:
                    sm = re.match(r"^[-*]\s+\*\*([^*]+)\*\*\s*:\s*(.+)$", stripped)
                    if sm:
                        skey = sm.group(1).strip().lower()
                        sval = sm.group(2).strip()
                        if skey in ("pros", "pro", "upside", "upsides"):
                            current_option.pros.extend(_split_list_items(sval))
                        elif skey in ("cons", "con", "trade-off", "trade-offs", "tradeoff", "tradeoffs", "downside", "downsides"):
                            current_option.cons.extend(_split_list_items(sval))
                        elif skey in ("flip impact", "flip", "if chosen", "if selected"):
                            current_option.flip_impact = sval
                        continue
                    if stripped.startswith(("- ", "* ")):
                        item_txt = stripped[2:].strip()
                        if current_option.cons:
                            current_option.cons.append(item_txt)
                        else:
                            current_option.pros.append(item_txt)
                        continue

                if not is_indented:
                    fm = re.match(r"^[-*]\s+\*\*([^*]+)\*\*\s*:\s*(.+)$", stripped)
                    if fm:
                        fkey = fm.group(1).strip().lower()
                        fval = fm.group(2).strip()
                        if fkey in ("context", "why", "question"):
                            current_decision.context = fval
                        elif fkey in ("affects", "steps", "impact"):
                            nums = re.findall(r"(?:step[\s#-]*|#step-)(\d+)", fval, re.IGNORECASE)
                            seen_a: set[str] = set()
                            for n_str in nums:
                                sid = f"step-{int(n_str)}"
                                if sid not in seen_a:
                                    seen_a.add(sid)
                                    current_decision.affects.append(sid)
                        continue

            if current_decision is None and stripped.startswith("|") and stripped.endswith("|"):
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
                    current_step.risk = fval
                    continue
                if fkey == "deviation":
                    current_step.deviation = fval
                    continue
                if fkey in ("commit", "commits"):
                    current_step.commit_hint = strip_md_inline(fval)
                    continue
                if fkey in ("targets", "target", "files"):
                    current_step.targets.extend(parse_targets(fval, repo))
                    continue
            if line.startswith(("  - ", "  * ", "\t- ", "\t* ")) and current_step.bullets:
                current_step.bullets[-1]["sub"].append(stripped[2:].strip())
            elif stripped.startswith(("- ", "* ")):
                current_step.bullets.append({"text": stripped[2:].strip(), "sub": []})

    finish_decision()
    finish_step()

    # Legacy pipe-table fallback when no structured #### DN blocks were provided
    if not plan.decisions and len(decision_rows) >= 2:
        data_rows = []
        for row in decision_rows:
            cells = _split_pipe_row(row)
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
            ddefault_raw = cells[2]
            dalt_raw = cells[3] if len(cells) >= 4 else ""
            opts: list[DecisionOption] = []
            def_t, def_s = _split_option_head(ddefault_raw)
            opts.append(DecisionOption(id="A", title=def_t, summary=def_s, recommended=True))
            if dalt_raw:
                flip_txt = ""
                alt_body = dalt_raw
                fm = re.search(r"(?:Flip\s+impact|Flip)\s*:\s*(.+)$", dalt_raw, re.IGNORECASE)
                if fm:
                    flip_txt = fm.group(1).strip()
                    alt_body = dalt_raw[: fm.start()].strip().rstrip(".")
                alt_t, alt_s = _split_option_head(alt_body)
                opts.append(DecisionOption(id="B", title=alt_t, summary=alt_s, recommended=False, flip_impact=flip_txt))
            plan.decisions.append(Decision(id=did, title=dtitle, options=opts))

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
            if t.start_line is not None and t.end_line is not None and t.end_line != t.start_line:
                copy_loc = f"{t.relpath}:{t.start_line}-{t.end_line}"
            elif t.start_line is not None:
                copy_loc = f"{t.relpath}:{t.start_line}"
            else:
                copy_loc = t.relpath
            gh_url = None if t.is_new else github_blob_url(gh_base, pin_sha, t.relpath, t.start_line, t.end_line)
            raw = None if t.is_new else read_file_bytes(repo, plan_ref, t.relpath)
            if raw is None:
                step_peeks.append(
                    {
                        "label": t.label,
                        "relpath": t.relpath,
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
        probe = run_cmd(
            [nix, "develop", str(repo), "--command", "sh", "-c", "command -v difft"],
            cwd=repo,
            timeout=60,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            lines = [ln.strip() for ln in probe.stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()]
            difft_bin = lines[-1] if lines else ""
            if difft_bin and os.path.isfile(difft_bin) and os.access(difft_bin, os.X_OK):
                vr = run_cmd([difft_bin, "--version"], timeout=5)
                ver = vr.stdout.decode("utf-8", errors="replace").splitlines()[0].strip() if vr.returncode == 0 and vr.stdout else "difft"
                return [difft_bin], ver
    return None, "git diff (fallback)"


def byte_to_char_map(text: str) -> list[int]:
    """Map UTF-8 byte offsets (0..len(encoded)) to Python str character indices."""
    total_bytes = len(text.encode("utf-8"))
    b2c = [0] * (total_bytes + 1)
    byte_pos = 0
    for char_idx, ch in enumerate(text):
        blen = len(ch.encode("utf-8"))
        for k in range(blen):
            b2c[byte_pos + k] = char_idx
        byte_pos += blen
    b2c[byte_pos] = len(text)
    return b2c


def merge_token_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s[0], s[1]))
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        ps, pe = merged[-1]
        if start <= pe:
            merged[-1] = (ps, max(pe, end))
        else:
            merged.append((start, end))
    return merged


def line_segments(text: str, byte_spans: list[tuple[int, int]]) -> list[dict[str, Any]]:
    if not byte_spans:
        return [{"t": text, "c": False}] if text else []
    if text.isascii():
        char_spans = byte_spans
    else:
        b2c = byte_to_char_map(text)
        max_b = len(b2c) - 1
        char_spans = []
        for s, e in byte_spans:
            cs = b2c[max(0, min(s, max_b))]
            ce = b2c[max(0, min(e, max_b))]
            if ce > cs:
                char_spans.append((cs, ce))
    if not char_spans:
        return [{"t": text, "c": False}] if text else []
    merged = merge_token_spans(char_spans)
    segs: list[dict[str, Any]] = []
    pos = 0
    n = len(text)
    for start, end in merged:
        s = max(pos, min(start, n))
        e = max(s, min(end, n))
        if s > pos:
            segs.append({"t": text[pos:s], "c": False})
        if e > s:
            segs.append({"t": text[s:e], "c": True})
        pos = e
    if pos < n:
        segs.append({"t": text[pos:], "c": False})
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

    lhs_marks: dict[int, list[tuple[int, int]]] = {}
    rhs_marks: dict[int, list[tuple[int, int]]] = {}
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
                    if isinstance(s, int) and isinstance(e, int) and e > s:
                        spans.append((s, e))

    def clamp_idx(idx: int | None, limit: int) -> int | None:
        if idx is None or not isinstance(idx, int) or idx < 0 or idx >= limit:
            return None
        return idx

    raw_aligned_pairs: list[tuple[int | None, int | None]] = []
    raw_aligned = payload.get("aligned_lines")
    if isinstance(raw_aligned, list) and raw_aligned:
        for pair in raw_aligned:
            if isinstance(pair, list) and len(pair) == 2:
                raw_aligned_pairs.append((pair[0], pair[1]))
    else:
        # Fallback ordering when aligned_lines is absent
        keys: set[tuple[int, int, int | None, int | None]] = set()
        for ln in lhs_marks:
            keys.add((ln, -1, ln, None))
        for ln in rhs_marks:
            keys.add((ln, ln, None, ln))
        for _, _, l_idx, r_idx in sorted(keys):
            raw_aligned_pairs.append((l_idx, r_idx))

    # Filter out-of-bounds EOF sentinel pairs upfront (clamping one-sided OOB to None).
    aligned: list[tuple[int | None, int | None]] = []
    for li, ri in raw_aligned_pairs:
        cli = clamp_idx(li, len(lhs_lines))
        cri = clamp_idx(ri, len(rhs_lines))
        if cli is None and cri is None:
            continue
        aligned.append((cli, cri))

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
        lhs_obj = None
        rhs_obj = None
        l_ch = li is not None and li in lhs_marks
        r_ch = ri is not None and ri in rhs_marks
        if li is not None:
            txt = lhs_lines[li]
            lhs_obj = {
                "n": li + 1,
                "changed": l_ch or ri is None,
                "segs": line_segments(txt, lhs_marks.get(li, [])),
            }
        if ri is not None:
            txt = rhs_lines[ri]
            rhs_obj = {
                "n": ri + 1,
                "changed": r_ch or li is None,
                "segs": line_segments(txt, rhs_marks.get(ri, [])),
            }
        if lhs_obj is None and rhs_obj is None:
            continue
        if skipped > 0:
            rows.append({"type": "sep", "skipped": skipped})
            skipped = 0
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
        if line.startswith(("diff --git", "index ", "--- ", "+++ ", "similarity ", "rename ")):
            continue
        hm = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$", line)
        if hm:
            old_ln = int(hm.group(1))
            new_ln = int(hm.group(2))
            rows.append({"type": "hunk", "text": line})
            continue
        if line.startswith("+"):
            added += 1
            rows.append({"type": "row", "lhs": None, "rhs": {"n": new_ln, "changed": True, "segs": [{"t": line[1:], "c": False}]}})
            new_ln += 1
        elif line.startswith("-"):
            removed += 1
            rows.append({"type": "row", "lhs": {"n": old_ln, "changed": True, "segs": [{"t": line[1:], "c": False}]}, "rhs": None})
            old_ln += 1
        elif line.startswith(" "):
            txt = line[1:]
            rows.append(
                {
                    "type": "row",
                    "lhs": {"n": old_ln, "changed": False, "segs": [{"t": txt, "c": False}]},
                    "rhs": {"n": new_ln, "changed": False, "segs": [{"t": txt, "c": False}]},
                }
            )
            old_ln += 1
            new_ln += 1
    return rows, added, removed


def compute_unified_git_diff(
    repo: Path,
    lhs_ref: str | None,
    rhs_ref: str | None,
    relpath: str,
    lhs_relpath: str | None = None,
) -> str:
    paths = [lhs_relpath, relpath] if (lhs_relpath and lhs_relpath != relpath) else [relpath]
    if rhs_ref == "WORKTREE":
        if lhs_ref is None:
            return run_cmd(["git", "diff", "--no-index", "-U3", "/dev/null", str(repo / relpath)], cwd=repo).stdout.decode("utf-8", errors="replace")
        return run_cmd(["git", "diff", "--find-renames", "-U3", lhs_ref, "--", *paths], cwd=repo).stdout.decode("utf-8", errors="replace")
    if lhs_ref is None and rhs_ref is not None:
        return run_cmd(["git", "show", "-U3", "--pretty=format:", rhs_ref, "--", relpath], cwd=repo).stdout.decode("utf-8", errors="replace")
    assert lhs_ref is not None and rhs_ref is not None
    return run_cmd(["git", "diff", "--find-renames", "-U3", f"{lhs_ref}..{rhs_ref}", "--", *paths], cwd=repo).stdout.decode("utf-8", errors="replace")


def diff_single_file(
    repo: Path,
    difft_cmd: list[str] | None,
    lhs_ref: str | None,
    rhs_ref: str | None,
    relpath: str,
    change_type: str,
    gh_base: str | None,
    commit_sha: str | None = None,
    lhs_relpath: str | None = None,
) -> dict[str, Any]:
    read_lhs_path = lhs_relpath or relpath
    lhs_bytes = b"" if (change_type == "A" or lhs_ref is None) else (read_file_bytes(repo, lhs_ref, read_lhs_path) or b"")
    rhs_bytes = b"" if (change_type == "D" or rhs_ref is None) else (read_file_bytes(repo, rhs_ref, relpath) or b"")
    gh_url = None if change_type == "D" else github_blob_url(gh_base, commit_sha or (None if rhs_ref == "WORKTREE" else rhs_ref), relpath)

    base_entry: dict[str, Any] = {
        "relpath": relpath,
        "oldPath": read_lhs_path if read_lhs_path != relpath else "",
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

    if lhs_bytes == rhs_bytes and read_lhs_path == relpath:
        return {
            **base_entry,
            "kind": "ast_unchanged",
            "language": "Text",
            "added": 0,
            "removed": 0,
            "rows": [],
            "rawUnified": [],
        }

    unified_text = compute_unified_git_diff(repo, lhs_ref, rhs_ref, relpath, lhs_relpath=read_lhs_path)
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


def _parse_name_status_lines(output: str) -> dict[str, dict[str, str | None]]:
    files: dict[str, dict[str, str | None]] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if not parts or not parts[0]:
            continue
        status = parts[0][0]
        if status in ("R", "C") and len(parts) >= 3:
            old_path = parts[1].strip()
            rel = parts[2].strip()
            if rel:
                files[rel] = {"status": status, "old_path": old_path or None}
        else:
            rel = parts[-1].strip()
            if rel:
                files[rel] = {"status": status, "old_path": None}
    return files


def list_changed_files(repo: Path, base: str, head: str) -> dict[str, dict[str, str | None]]:
    """Return {relpath: {"status": A/M/D/R, "old_path": str|None}} for base..head."""
    if head == "WORKTREE":
        r = run_cmd(["git", "diff", "--name-status", "--find-renames", base], cwd=repo)
    else:
        r = run_cmd(["git", "diff", "--name-status", "--find-renames", f"{base}..{head}"], cwd=repo)
    changed = _parse_name_status_lines(r.stdout.decode("utf-8", errors="replace"))
    if head == "WORKTREE":
        u = run_cmd(["git", "ls-files", "--others", "--exclude-standard"], cwd=repo)
        for rel in u.stdout.decode("utf-8", errors="replace").splitlines():
            rel = rel.strip()
            if rel and rel not in changed:
                changed[rel] = {"status": "A", "old_path": None}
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
        fr = run_cmd(
            ["git", "diff-tree", "--no-commit-id", "--name-status", "-r", "--root", "-m", "--first-parent", "--find-renames", sha],
            cwd=repo,
        )
        files = _parse_name_status_lines(fr.stdout.decode("utf-8", errors="replace"))
        commits.append({"sha": sha, "subject": subj, "body": body, "files": files})
    return commits


def path_matches_target(relpath: str, target_rel: str) -> bool:
    t = target_rel.rstrip("/")
    if not t:
        return False
    return relpath == t or relpath.startswith(t + "/")


def _matches_any_step_target(relpath: str, step: Step, old_path: str | None = None) -> bool:
    for t in step.targets:
        if t.relpath.startswith("<"):
            continue
        if path_matches_target(relpath, t.relpath):
            return True
        if old_path and path_matches_target(old_path, t.relpath):
            return True
    return False


def build_review_data(
    plan: ParsedPlan,
    repo: Path,
    base_rev: str,
    head_rev: str,
    difft_cmd: list[str] | None,
    gh_base: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    head_commit = "HEAD" if head_rev == "WORKTREE" else head_rev
    all_changed = list_changed_files(repo, base_rev, head_rev)
    commits = list_commits(repo, base_rev, head_commit)
    base_sha = git_rev_parse(repo, base_rev)
    head_sha = git_rev_parse(repo, head_commit)

    # Identify step-tagged commits (deduplicated per step by SHA)
    step_commits: dict[str, list[dict[str, Any]]] = {s.id: [] for s in plan.steps}
    step_commit_shas: dict[str, set[str]] = {s.id: set() for s in plan.steps}
    step_by_id = {s.id.lower(): s for s in plan.steps}

    def add_step_commit(sid: str, c: dict[str, Any]) -> None:
        if c["sha"] not in step_commit_shas[sid]:
            step_commit_shas[sid].add(c["sha"])
            step_commits[sid].append(c)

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
            add_step_commit(sid, c)

    # Fallback: match step commit_hint SHAs even if outside tag syntax
    for s in plan.steps:
        if not step_commits[s.id] and s.commit_hint:
            for m in re.finditer(r"\b([0-9a-f]{7,40})\b", s.commit_hint):
                hint_sha = m.group(1)
                for c in commits:
                    if c["sha"].startswith(hint_sha):
                        add_step_commit(s.id, c)

    commit_index = {c["sha"]: idx for idx, c in enumerate(commits)}
    step_diffs: dict[str, list[dict[str, Any]]] = {}
    step_meta: dict[str, dict[str, Any]] = {}
    claimed_files: set[str] = set()
    earliest_tagged: dict[str, tuple[int, str, str | None]] = {}
    latest_tagged: dict[str, tuple[int, str]] = {}
    any_tagged = any(bool(v) for v in step_commits.values())

    # First pass: commit-tagged steps
    for s in plan.steps:
        sc = sorted(
            (c for c in step_commits[s.id] if c["sha"] in commit_index),
            key=lambda c: commit_index[c["sha"]],
        )
        if not sc:
            continue
        sc_shas = {c["sha"] for c in sc}
        all_step_files = sorted({rel for c in sc for rel in c["files"]})
        has_real_targets = any(not t.relpath.startswith("<") for t in s.targets)
        diffs: list[dict[str, Any]] = []
        for rel in all_step_files:
            claimed_files.add(rel)
            touching = [c for c in sc if rel in c["files"]]
            first_c = touching[0]
            last_c = touching[-1]
            first_idx = commit_index[first_c["sha"]]
            last_idx = commit_index[last_c["sha"]]
            first_meta = first_c["files"][rel]
            first_old = first_meta.get("old_path")
            if rel not in earliest_tagged or first_idx < earliest_tagged[rel][0]:
                earliest_tagged[rel] = (first_idx, first_c["sha"], first_old)
            if rel not in latest_tagged or last_idx > latest_tagged[rel][0]:
                latest_tagged[rel] = (last_idx, last_c["sha"])

            intervening_other = any(
                rel in commits[k]["files"] and commits[k]["sha"] not in sc_shas
                for k in range(first_idx + 1, last_idx)
            )
            outside = has_real_targets and not _matches_any_step_target(rel, s, old_path=first_old)
            if not intervening_other:
                first_sha = first_c["sha"]
                last_sha = last_c["sha"]
                lhs_ref = git_rev_parse(repo, f"{first_sha}^")
                lhs_path = first_old or rel
                lhs_exists = lhs_ref is not None and read_file_bytes(repo, lhs_ref, lhs_path) is not None
                rhs_exists = read_file_bytes(repo, last_sha, rel) is not None
                if first_old and lhs_exists and rhs_exists:
                    ct = "R"
                elif not lhs_exists and rhs_exists:
                    ct = "A"
                elif lhs_exists and not rhs_exists:
                    ct = "D"
                elif not lhs_exists and not rhs_exists:
                    continue
                else:
                    ct = "M"
                entry = diff_single_file(
                    repo, difft_cmd, lhs_ref, last_sha, rel, ct, gh_base, commit_sha=last_sha, lhs_relpath=first_old
                )
                if outside:
                    entry["outsideTargets"] = True
                diffs.append(entry)
            else:
                for c in touching:
                    lhs_ref = git_rev_parse(repo, f"{c['sha']}^")
                    fmeta = c["files"][rel]
                    entry = diff_single_file(
                        repo,
                        difft_cmd,
                        lhs_ref,
                        c["sha"],
                        rel,
                        fmeta["status"] or "M",
                        gh_base,
                        commit_sha=c["sha"],
                        lhs_relpath=fmeta.get("old_path"),
                    )
                    entry["dupCommit"] = True
                    if has_real_targets and not _matches_any_step_target(rel, s, old_path=fmeta.get("old_path")):
                        entry["outsideTargets"] = True
                    diffs.append(entry)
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
            fmeta = all_changed[rel]
            old_p = fmeta.get("old_path")
            if any(path_matches_target(rel, t.relpath) or (old_p and path_matches_target(old_p, t.relpath)) for t in s.targets if not t.relpath.startswith("<")):
                claimed_files.add(rel)
                ct = fmeta["status"] or "M"
                lhs_ref = None if ct == "A" and head_rev == "WORKTREE" and read_file_bytes(repo, base_rev, rel) is None else base_rev
                rhs_ref = None if ct == "D" else head_rev
                diffs.append(
                    diff_single_file(
                        repo,
                        difft_cmd,
                        lhs_ref,
                        rhs_ref,
                        rel,
                        ct,
                        gh_base,
                        commit_sha=head_sha if head_rev != "WORKTREE" else None,
                        lhs_relpath=old_p,
                    )
                )
        step_diffs[s.id] = diffs
        step_meta[s.id] = {"binding": "path", "commits": []}

    # Untouched planned targets
    for s in plan.steps:
        touched_paths: set[str] = set()
        for d in step_diffs.get(s.id, []):
            touched_paths.add(d["relpath"])
            if d.get("oldPath"):
                touched_paths.add(d["oldPath"])
        untouched = [
            t.relpath
            for t in s.targets
            if not t.relpath.startswith("<")
            and not any(path_matches_target(tp, t.relpath) for tp in touched_paths)
            and not any(path_matches_target(cp, t.relpath) for cp in all_changed)
        ]
        step_meta[s.id]["untouched"] = untouched

    # Scope drift: changed files unclaimed by any step
    drift: list[dict[str, Any]] = []
    for rel in sorted(all_changed):
        if rel in claimed_files:
            continue
        fmeta = all_changed[rel]
        old_p = fmeta.get("old_path")
        ct = fmeta["status"] or "M"
        lhs_ref = None if ct == "A" and head_rev == "WORKTREE" and read_file_bytes(repo, base_rev, rel) is None else base_rev
        rhs_ref = None if ct == "D" else head_rev
        drift.append(
            diff_single_file(
                repo,
                difft_cmd,
                lhs_ref,
                rhs_ref,
                rel,
                ct,
                gh_base,
                commit_sha=head_sha if head_rev != "WORKTREE" else None,
                lhs_relpath=old_p,
            )
        )

    # Surface untagged/worktree deltas on commit-claimed files so edits are never silently lost.
    for rel in sorted(latest_tagged):
        _, last_sha = latest_tagged[rel]
        if head_rev != "WORKTREE" and last_sha == head_sha:
            pass
        else:
            last_bytes = read_file_bytes(repo, last_sha, rel)
            head_bytes = read_file_bytes(repo, head_rev, rel)
            if last_bytes != head_bytes:
                if last_bytes is None and head_bytes is not None:
                    ct = "A"
                elif last_bytes is not None and head_bytes is None:
                    ct = "D"
                else:
                    ct = "M"
                entry = diff_single_file(
                    repo,
                    difft_cmd,
                    None if ct == "A" else last_sha,
                    None if ct == "D" else head_rev,
                    rel,
                    ct,
                    gh_base,
                    commit_sha=head_sha if head_rev != "WORKTREE" else None,
                )
                entry["driftReason"] = "untagged/worktree delta"
                drift.append(entry)

        _, first_sha, first_old = earliest_tagged[rel]
        first_parent = git_rev_parse(repo, f"{first_sha}^")
        if first_parent and first_parent != base_sha:
            pre_rel = first_old or rel
            base_bytes = read_file_bytes(repo, base_rev, pre_rel)
            pre_bytes = read_file_bytes(repo, first_parent, pre_rel)
            if base_bytes != pre_bytes and not (first_old and first_old in latest_tagged):
                if base_bytes is None and pre_bytes is not None:
                    ct = "A"
                elif base_bytes is not None and pre_bytes is None:
                    ct = "D"
                else:
                    ct = "M"
                entry = diff_single_file(
                    repo,
                    difft_cmd,
                    None if ct == "A" else base_rev,
                    None if ct == "D" else first_parent,
                    pre_rel,
                    ct,
                    gh_base,
                    commit_sha=first_parent,
                )
                entry["driftReason"] = "untagged/worktree delta"
                drift.append(entry)

    # Deduplicate line totals if a commit is referenced by multiple steps.
    seen_totals: set[tuple[str, str, str, str]] = set()
    total_added = 0
    total_removed = 0
    for d in [*(x for ds in step_diffs.values() for x in ds), *drift]:
        tk = (d["relpath"], d.get("commit", ""), d.get("driftReason", ""), d.get("changeType", ""))
        if tk in seen_totals:
            continue
        seen_totals.add(tk)
        total_added += d["added"]
        total_removed += d["removed"]

    planned_unique = {t.relpath for s in plan.steps for t in s.targets if not t.relpath.startswith("<")}

    return (
        {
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
        },
        commits,
    )


def json_safe_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>__PAGE_TITLE__</title>
  <script src="__TAILWIND_CDN__"></script>
  <style>
    body { font-size: 13px; }
    .diff-grid { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 12px; line-height: 1.4; }
    .diff-line-add { background: color-mix(in srgb, var(--success) 12%, transparent); }
    .diff-line-del { background: color-mix(in srgb, var(--error) 12%, transparent); }
    .diff-tok-add { background: color-mix(in srgb, var(--success) 32%, transparent); border-radius: 2px; }
    .diff-tok-del { background: color-mix(in srgb, var(--error) 32%, transparent); border-radius: 2px; }
    .syn-kw { color: var(--chart-4); font-weight: 500; }
    .syn-ty { color: var(--chart-2); }
    .syn-str { color: var(--chart-3); }
    .syn-num { color: var(--chart-5); }
    .syn-cmt { color: var(--muted-foreground); font-style: italic; }
    .syn-fn { color: var(--link); }
    .syn-attr { color: var(--warning); }
    .syn-key { color: var(--chart-1); }
    .peek-focus { background: color-mix(in srgb, var(--primary) 14%, transparent); }
    .badge-core { background: color-mix(in srgb, var(--primary) 16%, transparent); color: var(--primary); }
    .badge-risk { background: color-mix(in srgb, var(--error) 16%, transparent); color: var(--error); }
    .badge-test { background: color-mix(in srgb, var(--success) 16%, transparent); color: var(--success); }
    .badge-mech { background: color-mix(in srgb, var(--muted-foreground) 16%, transparent); color: var(--muted-foreground); }
    .badge-warn { background: color-mix(in srgb, var(--warning) 18%, transparent); color: var(--warning); }
    .pill-active { background: var(--primary); color: var(--primary-foreground); border-color: var(--primary); }
    details > summary { list-style: none; cursor: pointer; }
    details > summary::-webkit-details-marker { display: none; }
    details[open] > summary .chev { transform: rotate(90deg); }
    .chev { transition: transform 120ms ease; display: inline-block; }
    .sticky-top { position: sticky; top: 0; z-index: 30; backdrop-filter: blur(8px); background: color-mix(in srgb, var(--background) 93%, transparent); }
    .sticky-bot { position: sticky; bottom: 0; z-index: 30; backdrop-filter: blur(8px); background: color-mix(in srgb, var(--card) 94%, transparent); }
    .accent-primary { border-left: 4px solid var(--primary); }
    .accent-error { border-left: 4px solid var(--error); }
    .accent-warning { border-left: 4px solid var(--warning); }
    .accent-success { border-left: 2px solid var(--success); }
    .accent-bar-primary { background: var(--primary); }
    .accent-bar-warning { background: var(--warning); }
    .accent-bar-muted { background: var(--muted-foreground); }
    .kb-active { outline: 2px solid var(--primary); outline-offset: -2px; }
    .progress-track { height: 3px; background: var(--secondary); overflow: hidden; }
    .progress-fill { height: 100%; background: var(--success); transition: width 150ms ease; }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased m-0 p-0">
  <div id="app" class="w-full max-w-none pb-24"></div>
  <script id="plan-data" type="application/json">__PLAN_JSON__</script>
  <script>
  (function () {
    const data = JSON.parse(document.getElementById("plan-data").textContent);
    const STORAGE_KEY = `sres-plan-v1:${data.mode}:${data.plan.title}`;
    const MAX_INITIAL_DIFF_ROWS = 200;
    const state = {
      attention: "focus",
      diffView: window.innerWidth < 768 ? "unified" : "split",
      verdict: "approve",
      manualVerdict: false,
      selectedOption: {},
      notes: {},
      reviewed: {},
      fullDiff: {},
      openMap: {},
      editingNote: null,
      modalOpen: false,
      helpOpen: false,
      copiedFeedback: false,
      feedbackText: "",
      kbIndex: -1
    };
    let copiedTimer = null;

    function loadDraft() {
      try {
        const raw = window.localStorage.getItem(STORAGE_KEY);
        if (!raw) return;
        const saved = JSON.parse(raw);
        if (!saved || typeof saved !== "object") return;
        if (saved.notes && typeof saved.notes === "object") state.notes = saved.notes;
        if (saved.selectedOption && typeof saved.selectedOption === "object") state.selectedOption = saved.selectedOption;
        if (saved.reviewed && typeof saved.reviewed === "object") state.reviewed = saved.reviewed;
        if (saved.verdict === "approve" || saved.verdict === "changes") state.verdict = saved.verdict;
        if (typeof saved.manualVerdict === "boolean") state.manualVerdict = saved.manualVerdict;
      } catch (_) {}
    }

    function saveDraft() {
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({
          notes: state.notes,
          selectedOption: state.selectedOption,
          reviewed: state.reviewed,
          verdict: state.verdict,
          manualVerdict: state.manualVerdict
        }));
      } catch (_) {}
    }

    loadDraft();

    const app = document.getElementById("app");
    // @hl-start
    function esc(s) {
      return String(s ?? "").replace(/[&<>"']/g, c => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[c]));
    }

    function detectLang(relpath, hint) {
      const h = String(hint || "").toLowerCase();
      if (h.includes("rust")) return "rust";
      if (h.includes("python")) return "python";
      if (h.includes("nix")) return "nix";
      if (h.includes("bash") || h.includes("shell") || h === "sh") return "bash";
      if (h.includes("json")) return "json";
      if (h.includes("toml")) return "toml";
      if (h.includes("yaml") || h.includes("yml")) return "yaml";
      if (h.includes("markdown") || h === "md") return "markdown";
      if (h.includes("javascript") || h.includes("typescript") || h === "js" || h === "ts") return "js";
      const p = String(relpath || "").toLowerCase();
      const dot = p.lastIndexOf(".");
      const ext = dot >= 0 ? p.slice(dot) : "";
      if (ext === ".rs") return "rust";
      if (ext === ".py") return "python";
      if (ext === ".nix") return "nix";
      if (ext === ".sh" || ext === ".bash" || p.endsWith(".envrc")) return "bash";
      if (ext === ".json") return "json";
      if (ext === ".toml" || ext === ".lock") return "toml";
      if (ext === ".yml" || ext === ".yaml") return "yaml";
      if (ext === ".md") return "markdown";
      if (ext === ".js" || ext === ".mjs" || ext === ".ts" || ext === ".tsx" || ext === ".jsx") return "js";
      return "text";
    }

    const KW_SETS = {
      rust: new Set(["pub", "fn", "let", "mut", "struct", "enum", "impl", "trait", "use", "mod", "crate", "super", "self", "Self", "where", "for", "in", "if", "else", "match", "loop", "while", "return", "break", "continue", "const", "static", "type", "as", "ref", "move", "async", "await", "unsafe", "extern", "dyn", "true", "false", "Some", "None", "Ok", "Err"]),
      python: new Set(["def", "class", "import", "from", "as", "return", "if", "elif", "else", "for", "while", "in", "not", "and", "or", "is", "with", "try", "except", "finally", "raise", "yield", "lambda", "pass", "break", "continue", "True", "False", "None", "async", "await", "nonlocal", "global", "assert", "del"]),
      nix: new Set(["let", "in", "with", "inherit", "if", "then", "else", "import", "rec", "true", "false", "null", "assert", "or"]),
      bash: new Set(["if", "then", "else", "elif", "fi", "for", "do", "done", "while", "case", "esac", "in", "local", "export", "set", "unset", "return", "exit", "function", "echo", "true", "false", "command"]),
      json: new Set(["true", "false", "null"]),
      toml: new Set(["true", "false"]),
      yaml: new Set(["true", "false", "null"]),
      js: new Set(["const", "let", "var", "function", "return", "if", "else", "for", "while", "of", "in", "new", "try", "catch", "finally", "throw", "true", "false", "null", "undefined", "class", "import", "export", "async", "await", "switch", "case", "break", "continue"])
    };
    const RUST_PRIMS = new Set(["u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64", "bool", "char", "str"]);

    function tokenizeLine(line, lang) {
      if (!line || lang === "text") return [];
      const spans = [];
      const n = line.length;
      if (lang === "markdown") {
        if (/^\s{0,3}#{1,6}\s/.test(line)) return [[0, n, "syn-fn"]];
        if (/^\s*>/.test(line)) return [[0, n, "syn-cmt"]];
        let pos = 0;
        while (pos < n) {
          if (line[pos] === "`") {
            const end = line.indexOf("`", pos + 1);
            if (end > pos) { spans.push([pos, end + 1, "syn-str"]); pos = end + 1; continue; }
          }
          if (line.startsWith("**", pos)) {
            const end = line.indexOf("**", pos + 2);
            if (end > pos + 2) { spans.push([pos, end + 2, "syn-kw"]); pos = end + 2; continue; }
          }
          pos++;
        }
        return spans;
      }

      const trimmedStart = line.search(/\S/);
      if (trimmedStart >= 0) {
        if (lang === "rust" && line.startsWith("#", trimmedStart) && (line[trimmedStart + 1] === "[" || line[trimmedStart + 1] === "!")) {
          spans.push([trimmedStart, n, "syn-attr"]);
          return spans;
        }
        if (lang === "python" && line[trimmedStart] === "@") {
          spans.push([trimmedStart, n, "syn-attr"]);
          return spans;
        }
        if (lang === "toml" && line[trimmedStart] === "[") {
          const close = line.indexOf("]", trimmedStart);
          if (close > trimmedStart) {
            spans.push([trimmedStart, close + 1, "syn-attr"]);
            return spans;
          }
        }
      }

      const kw = KW_SETS[lang] || new Set();
      let i = 0;
      let prevWord = "";
      while (i < n) {
        const ch = line[i];
        // Line comments
        if ((lang === "rust" || lang === "js") && ch === "/" && line[i + 1] === "/") {
          spans.push([i, n, "syn-cmt"]);
          break;
        }
        if ((lang === "python" || lang === "nix" || lang === "bash" || lang === "toml" || lang === "yaml") && ch === "#") {
          spans.push([i, n, "syn-cmt"]);
          break;
        }
        // Strings
        if (ch === '"' || (ch === "'" && (lang === "python" || lang === "bash" || lang === "yaml" || lang === "js")) || (ch === "`" && lang === "js")) {
          const q = ch;
          let j = i + 1;
          while (j < n) {
            if (line[j] === "\\" && j + 1 < n) { j += 2; continue; }
            if (line[j] === q) { j++; break; }
            j++;
          }
          if (lang === "json" && /^\s*:/.test(line.slice(j))) {
            spans.push([i, j, "syn-key"]);
          } else {
            spans.push([i, j, "syn-str"]);
          }
          i = j;
          prevWord = "";
          continue;
        }
        // Rust char literal vs lifetime
        if (lang === "rust" && ch === "'") {
          const cm = line.slice(i).match(/^'(?:\\.|[^'\\])'/);
          if (cm) {
            spans.push([i, i + cm[0].length, "syn-str"]);
            i += cm[0].length;
            continue;
          }
          const lm = line.slice(i).match(/^'[A-Za-z_][A-Za-z0-9_]*/);
          if (lm) {
            spans.push([i, i + lm[0].length, "syn-ty"]);
            i += lm[0].length;
            continue;
          }
        }
        // Bash variable expansion
        if (lang === "bash" && ch === "$") {
          const vm = line.slice(i).match(/^\$(?:\{[^}]+\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@#?$!*_-])/);
          if (vm) {
            spans.push([i, i + vm[0].length, "syn-key"]);
            i += vm[0].length;
            continue;
          }
        }
        // Numbers / SNES $XXXX hex
        if (/[0-9]/.test(ch) && (i === 0 || !/[A-Za-z_]/.test(line[i - 1]))) {
          const nm = line.slice(i).match(/^(?:0[xXbBoO][0-9a-fA-F_]+|[0-9][0-9_]*(?:\.[0-9_]+)?(?:[uif](?:8|16|32|64|128|size))?)/);
          if (nm) {
            spans.push([i, i + nm[0].length, "syn-num"]);
            i += nm[0].length;
            continue;
          }
        }
        // Python string prefixes r"...", f"...", b"..."
        if (lang === "python" && (ch === "r" || ch === "f" || ch === "b" || ch === "u") && (line[i + 1] === '"' || line[i + 1] === "'")) {
          const q = line[i + 1];
          let j = i + 2;
          while (j < n) {
            if (line[j] === "\\" && j + 1 < n) { j += 2; continue; }
            if (line[j] === q) { j++; break; }
            j++;
          }
          spans.push([i, j, "syn-str"]);
          i = j;
          prevWord = "";
          continue;
        }
        // Identifiers & keys
        if (/[A-Za-z_]/.test(ch)) {
          const wm = line.slice(i).match(/^[A-Za-z_][A-Za-z0-9_-]*/);
          const word = (lang === "nix" || lang === "yaml" || lang === "toml") ? wm[0] : line.slice(i).match(/^[A-Za-z_][A-Za-z0-9_]*/)[0];
          const j = i + word.length;
          const rest = line.slice(j);
          if ((lang === "toml" || lang === "nix") && /^\s*=/.test(rest) && !/^==/.test(rest.trimStart())) {
            spans.push([i, j, "syn-key"]);
          } else if (lang === "yaml" && /^\s*:/.test(rest)) {
            spans.push([i, j, "syn-key"]);
          } else if (lang === "rust" && rest.startsWith("!")) {
            spans.push([i, j + 1, "syn-fn"]);
            i = j + 1;
            prevWord = word;
            continue;
          } else if (prevWord === "fn" || prevWord === "def" || prevWord === "function" || prevWord === "class") {
            spans.push([i, j, prevWord === "class" ? "syn-ty" : "syn-fn"]);
          } else if (kw.has(word)) {
            spans.push([i, j, "syn-kw"]);
          } else if (lang === "rust" && (RUST_PRIMS.has(word) || /^[A-Z][A-Za-z0-9_]*$/.test(word))) {
            spans.push([i, j, "syn-ty"]);
          } else if (lang === "js" && /^[A-Z][A-Za-z0-9_]*$/.test(word)) {
            spans.push([i, j, "syn-ty"]);
          }
          prevWord = word;
          i = j;
          continue;
        }
        if (!/\s/.test(ch)) prevWord = "";
        i++;
      }
      return spans;
    }

    function renderHighlightedLine(text, lang) {
      if (!text) return "&nbsp;";
      const syn = tokenizeLine(text, lang);
      if (!syn.length) return esc(text);
      let out = "";
      let pos = 0;
      for (const [s, e, cls] of syn) {
        if (s > pos) out += esc(text.slice(pos, s));
        out += `<span class="${cls}">${esc(text.slice(s, e))}</span>`;
        pos = e;
      }
      if (pos < text.length) out += esc(text.slice(pos));
      return out;
    }

    function renderSegs(segs, tokCls, lang) {
      if (!segs || !segs.length) return "&nbsp;";
      const full = segs.map(s => s.t || "").join("");
      if (!full) return "&nbsp;";
      const changed = [];
      let cursor = 0;
      for (const seg of segs) {
        const txt = seg.t || "";
        if (seg.c && txt.length) changed.push([cursor, cursor + txt.length]);
        cursor += txt.length;
      }
      const syn = tokenizeLine(full, lang);
      const pts = new Set([0, full.length]);
      for (const [s, e] of changed) { pts.add(s); pts.add(e); }
      for (const [s, e] of syn) { pts.add(s); pts.add(e); }
      const sorted = Array.from(pts).sort((a, b) => a - b);

      let out = "";
      let ci = 0;
      let si = 0;
      for (let k = 0; k + 1 < sorted.length; k++) {
        const a = sorted[k], b = sorted[k + 1];
        if (b <= a) continue;
        while (ci < changed.length && changed[ci][1] <= a) ci++;
        while (si < syn.length && syn[si][1] <= a) si++;
        const isCh = Boolean(tokCls) && ci < changed.length && changed[ci][0] <= a && changed[ci][1] >= b;
        const synCls = si < syn.length && syn[si][0] <= a && syn[si][1] >= b ? syn[si][2] : "";
        const slice = esc(full.slice(a, b));
        if (isCh || synCls) {
          const cls = [isCh ? tokCls : "", synCls].filter(Boolean).join(" ");
          out += `<span class="${cls}">${slice}</span>`;
        } else {
          out += slice;
        }
      }
      return out || "&nbsp;";
    }
    function inlineMd(s) {
      let out = esc(s);
      const codes = [];
      out = out.replace(/`([^`]+)`/g, (_, code) => {
        const idx = codes.length;
        codes.push(`<code class="px-1 py-0.5 rounded bg-[var(--secondary)] text-[var(--code-foreground)] text-xs font-mono">${code}</code>`);
        return `\uE000C${idx}\uE001`;
      });
      out = out.replace(/\[([^\]]+)\]\(((?:[^()\s]+|\([^()\s]*\))+)\)/g, (_, label, url) => {
        if (/^https?:\/\//.test(url)) return `<a href="${url}" target="_blank" rel="noopener" class="underline text-[var(--link)]">${label}</a>`;
        return `<code class="px-1 py-0.5 rounded bg-[var(--secondary)] text-[var(--code-foreground)] text-xs font-mono">${label}</code>`;
      });
      out = out.replace(/\*\*([^*]+)\*\*/g, '<strong class="font-semibold">$1</strong>');
      out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
      out = out.replace(/\uE000C(\d+)\uE001/g, (_, i) => codes[Number(i)]);
      return out;
    }
    // @hl-end

    function tagBadge(tag) {
      const t = tag.toLowerCase();
      let cls = "badge-mech";
      if (t.includes("core")) cls = "badge-core";
      else if (t.includes("risk")) cls = "badge-risk";
      else if (t.includes("test")) cls = "badge-test";
      return `<span class="px-1.5 py-0.5 rounded text-xs font-medium whitespace-nowrap ${cls}">${esc(tag)}</span>`;
    }

    function isOpen(detailId, defaultOpen) {
      return Object.prototype.hasOwnProperty.call(state.openMap, detailId)
        ? state.openMap[detailId]
        : Boolean(defaultOpen);
    }

    function snapshotOpenState() {
      app.querySelectorAll("details[data-detail-id]").forEach(d => {
        state.openMap[d.getAttribute("data-detail-id")] = d.open;
      });
    }

    function stepImportance(step) {
      const tags = (step.tags || []).map(t => t.toLowerCase());
      const sm = data.review ? (data.review.stepMeta[step.id] || {}) : {};
      const hasUntouched = (sm.untouched || []).length > 0;
      if (tags.some(t => t.includes("risk")) || hasUntouched) return "risk";
      if (step.deviation) return "deviation";
      if (tags.some(t => t.includes("core"))) return "core";
      if (tags.some(t => t.includes("test"))) return "test";
      return "mechanical";
    }

    function stepCardClasses(imp) {
      if (imp === "risk") return "accent-error bg-[var(--card)] border-[var(--card-border)]";
      if (imp === "deviation") return "accent-warning bg-[var(--card)] border-[var(--card-border)]";
      if (imp === "core") return "accent-primary bg-[var(--card)] border-[var(--card-border)]";
      if (imp === "test") return "accent-success bg-[var(--card)] border-[var(--card-border)]";
      return "bg-[var(--sidebar)] border-[var(--border)]";
    }

    function stepHasAttention(step) {
      const tags = (step.tags || []).map(t => t.toLowerCase());
      const hasDev = Boolean(step.deviation);
      const sm = data.review ? (data.review.stepMeta[step.id] || {}) : {};
      const hasUntouched = (sm.untouched || []).length > 0;
      if (state.attention === "all") return true;
      if (state.attention === "tests") return tags.some(t => t.includes("test"));
      if (state.attention === "drift") return hasDev || hasUntouched;
      return stepImportance(step) !== "mechanical";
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

    function sectionHeader(barCls, title, pillHtml, subtitle) {
      return `<div class="flex flex-wrap items-end justify-between gap-2 pb-2.5 border-b border-[var(--border)]">
        <div class="flex items-center gap-2.5 min-w-0">
          <span class="w-1 h-5 rounded-full shrink-0 ${barCls}"></span>
          <h2 class="text-base font-bold tracking-tight text-[var(--foreground)]">${esc(title)}</h2>
          ${pillHtml || ""}
        </div>
        ${subtitle ? `<div class="text-xs text-[var(--muted-foreground)]">${esc(subtitle)}</div>` : ""}
      </div>`;
    }

    function renderNoteBlock(noteKey, placeholder) {
      const hasNote = Boolean(state.notes[noteKey] && state.notes[noteKey].trim());
      if (state.editingNote === noteKey) {
        return `<div class="p-2 border-t border-[var(--border)] bg-[var(--sidebar)] flex flex-wrap gap-2 items-center">
          <input type="text" data-note-input="${esc(noteKey)}" value="${esc(state.notes[noteKey] || "")}" placeholder="${esc(placeholder)}" class="flex-1 min-w-[180px] px-2.5 py-1 text-xs rounded border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)]" />
          <button type="button" data-note-save="${esc(noteKey)}" class="px-2.5 py-1 text-xs rounded bg-[var(--primary)] text-[var(--primary-foreground)] font-medium">Save</button>
          <button type="button" data-note-cancel="1" class="px-2 py-1 text-xs rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Cancel</button>
        </div>`;
      }
      if (hasNote) {
        return `<div class="px-3 py-1.5 border-t border-[var(--border)] text-xs bg-[var(--accent)] flex items-center justify-between gap-2">
          <span class="min-w-0 break-words"><strong>Note:</strong> ${esc(state.notes[noteKey])}</span>
          <div class="flex items-center gap-2 shrink-0">
            <button type="button" data-note-edit="${esc(noteKey)}" class="text-[var(--link)] underline">Edit</button>
            <button type="button" data-note-del="${esc(noteKey)}" class="text-[var(--error)] underline">Delete</button>
          </div>
        </div>`;
      }
      return "";
    }

    function renderDiffRows(rows, lang, diffKey) {
      if (!rows || !rows.length) {
        return `<div class="p-3 text-xs text-[var(--muted-foreground)]">No displayable lines.</div>`;
      }
      const isExpanded = !diffKey || Boolean(state.fullDiff[diffKey]);
      const capped = !isExpanded && rows.length > MAX_INITIAL_DIFF_ROWS;
      const shownRows = capped ? rows.slice(0, MAX_INITIAL_DIFF_ROWS) : rows;
      let out = "";
      if (state.diffView === "unified") {
        out = `<div class="overflow-x-auto diff-grid"><table class="min-w-full border-collapse"><colgroup><col style="width:2.75rem"><col style="width:2.75rem"><col></colgroup>`;
        for (const r of shownRows) {
          if (r.type === "sep") {
            out += `<tr><td colspan="3" class="px-3 py-0.5 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">... ${r.skipped} unchanged lines ...</td></tr>`;
            continue;
          }
          if (r.type === "hunk") {
            out += `<tr><td colspan="3" class="px-3 py-0.5 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">${esc(r.text)}</td></tr>`;
            continue;
          }
          const l = r.lhs, ri = r.rhs;
          const bothSame = l && ri && !l.changed && !ri.changed;
          if (bothSame) {
            out += `<tr><td class="py-0 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${l.n}</td><td class="py-0 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ri.n}</td><td class="py-0 px-2 whitespace-pre">${renderSegs(ri.segs, "", lang)}</td></tr>`;
          } else {
            if (l && (l.changed || !ri)) {
              out += `<tr class="diff-line-del"><td class="py-0 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${l.n}</td><td class="py-0 px-1.5 text-right select-none text-[var(--error)] border-r border-[var(--border)]">−</td><td class="py-0 px-2 whitespace-pre">${renderSegs(l.segs, "diff-tok-del", lang)}</td></tr>`;
            }
            if (ri && (ri.changed || !l)) {
              out += `<tr class="diff-line-add"><td class="py-0 px-1.5 text-right select-none text-[var(--success)] border-r border-[var(--border)]">+</td><td class="py-0 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ri.n}</td><td class="py-0 px-2 whitespace-pre">${renderSegs(ri.segs, "diff-tok-add", lang)}</td></tr>`;
            }
          }
        }
        out += `</table></div>`;
      } else {
        // Split view with explicit colgroup so line numbers stay compact and show +/− markers.
        out = `<div class="overflow-x-auto diff-grid"><table class="table-fixed w-full border-collapse"><colgroup><col style="width:3.5rem"><col style="width:calc(50% - 3.5rem)"><col style="width:3.5rem"><col style="width:calc(50% - 3.5rem)"></colgroup>`;
        for (const r of shownRows) {
          if (r.type === "sep") {
            out += `<tr><td colspan="4" class="px-3 py-0.5 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">... ${r.skipped} unchanged lines ...</td></tr>`;
            continue;
          }
          if (r.type === "hunk") {
            out += `<tr><td colspan="4" class="px-3 py-0.5 text-xs text-[var(--muted-foreground)] bg-[var(--sidebar)] border-y border-[var(--border)]">${esc(r.text)}</td></tr>`;
            continue;
          }
          const l = r.lhs, ri = r.rhs;
          const lCls = l && l.changed ? "diff-line-del" : "";
          const rCls = ri && ri.changed ? "diff-line-add" : "";
          const lGutter = l ? `${l.changed ? `<span class="inline-block w-2.5 text-left text-[var(--error)]">−</span>` : ""}${l.n}` : "";
          const rGutter = ri ? `${ri.changed ? `<span class="inline-block w-2.5 text-left text-[var(--success)]">+</span>` : ""}${ri.n}` : "";
          out += `<tr>
            <td class="py-0 px-1.5 text-right select-none align-top text-[var(--muted-foreground)] border-r border-[var(--border)] ${lCls}">${lGutter}</td>
            <td class="py-0 px-2 whitespace-pre-wrap [overflow-wrap:anywhere] align-top border-r border-[var(--border)] ${lCls}">${l ? renderSegs(l.segs, "diff-tok-del", lang) : ""}</td>
            <td class="py-0 px-1.5 text-right select-none align-top text-[var(--muted-foreground)] border-r border-[var(--border)] ${rCls}">${rGutter}</td>
            <td class="py-0 px-2 whitespace-pre-wrap [overflow-wrap:anywhere] align-top ${rCls}">${ri ? renderSegs(ri.segs, "diff-tok-add", lang) : ""}</td>
          </tr>`;
        }
        out += `</table></div>`;
      }
      if (capped) {
        const remaining = rows.length - MAX_INITIAL_DIFF_ROWS;
        out += `<div class="px-3 py-2 border-t border-[var(--border)] bg-[var(--sidebar)] flex items-center justify-between gap-2 text-xs">
          <span class="text-[var(--muted-foreground)]">Showing first ${MAX_INITIAL_DIFF_ROWS} of ${rows.length} rows</span>
          <button type="button" data-expand-diff="${esc(diffKey)}" class="px-2.5 py-1 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)] font-medium">Show all ${rows.length} rows (${remaining} more)</button>
        </div>`;
      }
      return out;
    }

    function diffCardKey(d, notePrefix) {
      const suffix = d.dupCommit && d.commit ? `@${d.commit}` : (d.driftReason ? `@delta` : "");
      return `${notePrefix}:${d.relpath}${suffix}`;
    }

    function renderDiffCard(d, notePrefix, parentOpenId) {
      const diffKey = diffCardKey(d, notePrefix);
      const noteKey = diffKey;
      const detailId = `diff:${diffKey}`;
      const openIds = parentOpenId ? `${parentOpenId},${detailId}` : detailId;
      const hasNote = Boolean(state.notes[noteKey] && state.notes[noteKey].trim());
      const isReviewed = Boolean(state.reviewed[diffKey]);
      const lang = detectLang(d.relpath, d.language);
      const ctBadge = d.changeType === "A"
        ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-test">A</span>`
        : d.changeType === "D"
        ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-risk">D</span>`
        : d.changeType === "R"
        ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-warn">R</span>`
        : `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-core">M</span>`;
      let statusBadge = "";
      if (d.kind === "ast_unchanged") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">AST unchanged</span>`;
      else if (d.kind === "binary") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Binary</span>`;
      else if (d.kind === "unified") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">Unified fallback</span>`;
      const extraBadges = [
        d.outsideTargets ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn" title="Touched by this step's commit but not listed in step Targets">Outside Targets</span>` : "",
        d.driftReason ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">${esc(d.driftReason)}</span>` : "",
      ].filter(Boolean).join("");
      const pathLabel = d.oldPath ? `${d.oldPath} → ${d.relpath}` : d.relpath;

      let bodyHtml = "";
      if (d.kind === "binary") {
        bodyHtml = `<div class="p-3 text-xs text-[var(--muted-foreground)]">Binary asset: ${d.lhsBytes} B → ${d.rhsBytes} B (${d.rhsBytes - d.lhsBytes >= 0 ? "+" : ""}${d.rhsBytes - d.lhsBytes} B)</div>`;
      } else if (d.kind === "ast_unchanged") {
        const rawId = `raw:${diffKey}`;
        bodyHtml = `<div class="p-3 text-xs text-[var(--muted-foreground)] space-y-2">
          <div>Formatting/whitespace only — syntax tree unchanged.</div>
          ${d.rawUnified && d.rawUnified.length ? `<details data-detail-id="${esc(rawId)}" class="border border-[var(--border)] rounded" ${isOpen(rawId, false) ? "open" : ""}><summary class="px-2 py-1 text-xs font-medium bg-[var(--sidebar)]"><span class="chev mr-1">▸</span>Show raw whitespace diff (+${d.added} -${d.removed})</summary>${renderDiffRows(d.rawUnified, lang, rawId)}</details>` : ""}
        </div>`;
      } else {
        bodyHtml = renderDiffRows(d.rows, lang, diffKey);
      }

      return `<details data-detail-id="${esc(detailId)}" data-diff-key="${esc(diffKey)}" data-note-key="${esc(noteKey)}" data-open-ids="${esc(openIds)}" data-kb-card="diff" class="scroll-mt-28 border border-[var(--border)] rounded-md bg-[var(--background)] overflow-hidden transition-opacity ${isReviewed ? "opacity-70" : ""}" ${isOpen(detailId, false) ? "open" : ""}>
        <summary class="px-3 py-1.5 bg-[var(--sidebar)] flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
          <div class="flex flex-wrap items-center gap-2 min-w-0">
            <span class="chev text-[var(--muted-foreground)]">▸</span>
            <label class="flex items-center gap-1 cursor-pointer select-none" data-stop-prop="1" title="Mark file reviewed (shortcut: x)">
              <input type="checkbox" data-toggle-reviewed="${esc(diffKey)}" ${isReviewed ? "checked" : ""} class="accent-[var(--success)] cursor-pointer" />
            </label>
            ${ctBadge}
            <code class="text-xs font-mono truncate">${esc(pathLabel)}</code>
            ${statusBadge}
            ${extraBadges}
          </div>
          <div class="flex items-center gap-2 text-xs shrink-0">
            ${d.kind !== "binary" ? `<span class="font-mono text-[var(--success)]">+${d.added}</span><span class="font-mono text-[var(--error)]">-${d.removed}</span>` : ""}
            <button type="button" data-copy="${esc(d.relpath)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Copy</button>
            ${d.ghUrl ? `<a href="${esc(d.ghUrl)}" target="_blank" rel="noopener" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)]">GitHub</a>` : ""}
            <button type="button" data-note-edit="${esc(noteKey)}" data-open-ids="${esc(openIds)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">${hasNote ? "Edit Note" : "+ Note"}</button>
          </div>
        </summary>
        ${bodyHtml}
        ${renderNoteBlock(noteKey, `Review note for ${d.relpath}...`)}
      </details>`;
    }

    function renderPeekCard(p, stepId) {
      const noteKey = `peek:${stepId}:${p.copyLoc}`;
      const detailId = `peek:${stepId}:${p.copyLoc}`;
      const openIds = `step:${stepId},${detailId}`;
      const hasNote = Boolean(state.notes[noteKey] && state.notes[noteKey].trim());
      const lang = detectLang(p.relpath, "");
      let statusBadge = "";
      if (p.status === "new") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-test">New File</span>`;
      else if (p.status === "missing") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Not on disk</span>`;
      else if (p.status === "binary") statusBadge = `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Binary (${p.sizeBytes} B)</span>`;

      let bodyHtml = "";
      if (p.status === "ok" && p.lines.length) {
        bodyHtml = `<div class="overflow-x-auto diff-grid"><table class="min-w-full border-collapse"><colgroup><col style="width:3rem"><col></colgroup>` +
          p.lines.map(ln => `<tr class="${ln.focus ? "peek-focus" : ""}">
            <td class="py-0 px-1.5 text-right select-none text-[var(--muted-foreground)] border-r border-[var(--border)]">${ln.n}</td>
            <td class="py-0 px-2 whitespace-pre">${renderHighlightedLine(ln.text, lang)}</td>
          </tr>`).join("") +
          `</table>${p.truncated ? `<div class="px-3 py-1 text-xs text-[var(--muted-foreground)] border-t border-[var(--border)]">Showing lines ${p.startLine}–${p.endLine} of ${p.totalLines}</div>` : ""}</div>`;
      } else {
        bodyHtml = `<div class="px-3 py-2 text-xs text-[var(--muted-foreground)]">${p.status === "new" ? "New file to be created." : "No source preview available."}</div>`;
      }
      return `<details data-detail-id="${esc(detailId)}" data-note-key="${esc(noteKey)}" data-open-ids="${esc(openIds)}" data-kb-card="peek" class="scroll-mt-28 border border-[var(--border)] rounded-md bg-[var(--background)] overflow-hidden" ${isOpen(detailId, false) ? "open" : ""}>
        <summary class="px-3 py-1.5 bg-[var(--sidebar)] flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
          <div class="flex items-center gap-2 min-w-0">
            <span class="chev text-[var(--muted-foreground)]">▸</span>
            <code class="text-xs font-mono truncate">${esc(p.copyLoc)}</code>
            ${statusBadge}
          </div>
          <div class="flex items-center gap-1.5 text-xs shrink-0">
            <button type="button" data-copy="${esc(p.copyLoc)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Copy path</button>
            ${p.ghUrl ? `<a href="${esc(p.ghUrl)}" target="_blank" rel="noopener" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)]">GitHub</a>` : ""}
            <button type="button" data-note-edit="${esc(noteKey)}" data-open-ids="${esc(openIds)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">${hasNote ? "Edit Note" : "+ Note"}</button>
          </div>
        </summary>
        ${bodyHtml}
        ${renderNoteBlock(noteKey, `Note for ${p.copyLoc}...`)}
      </details>`;
    }

    function getDefaultOption(d) {
      const opts = d.options || [];
      return opts.find(o => o.recommended) || opts[0] || null;
    }

    function getSelectedOption(d) {
      const opts = d.options || [];
      const chosenId = state.selectedOption[d.id];
      return (chosenId ? opts.find(o => o.id === chosenId) : null) || getDefaultOption(d);
    }

    function isDecisionChanged(d) {
      const def = getDefaultOption(d);
      const sel = getSelectedOption(d);
      return Boolean(def && sel && sel.id !== def.id);
    }

    function decisionTagBadge(tag) {
      const t = tag.toLowerCase();
      let cls = "badge-mech";
      if (t.includes("hard to reverse") || t.includes("risk")) cls = "badge-risk";
      else if (t.includes("arch") || t.includes("core") || t.includes("api")) cls = "badge-warn";
      return `<span class="px-1.5 py-0.5 rounded text-xs font-medium whitespace-nowrap ${cls}">${esc(tag)}</span>`;
    }

    function buildFeedbackMarkdown() {
      const lines = [`**Review (${data.mode.toUpperCase()}): ${data.plan.title}**`, `- Verdict: ${state.verdict === "approve" ? "Approve" : "Request Changes"}`];
      const changed = (data.plan.decisions || []).filter(isDecisionChanged);
      if (changed.length) {
        lines.push("- Decision changes:");
        for (const d of changed) {
          const sel = getSelectedOption(d);
          const impact = sel && sel.flipImpact ? ` — If chosen: ${sel.flipImpact}` : "";
          lines.push(`  - Switch **${d.id}** (${d.title}) → **Option ${sel.id}** (${sel.title})${impact}`);
        }
      } else if ((data.plan.decisions || []).length && data.mode === "plan") {
        lines.push("- Decisions: Confirmed recommended defaults");
      }
      const noteKeys = Object.keys(state.notes).filter(k => state.notes[k] && state.notes[k].trim());
      if (noteKeys.length) {
        lines.push("- Notes:");
        for (const k of noteKeys) lines.push(`  - \`${k}\`: ${state.notes[k].trim()}`);
      }
      return lines.join("\n");
    }

    function renderOverviewSection(plan) {
      const meta = plan.meta || {};
      const goal = meta.goal || "";
      const restEntries = Object.entries(meta).filter(([k]) => k !== "goal" && k !== "issue" && k !== "linear");
      return `<section class="space-y-3">
        ${sectionHeader("accent-bar-primary", "Overview", "", "")}
        <div class="rounded-lg border border-[var(--card-border)] bg-[var(--card)] overflow-hidden">
          ${goal ? `<div class="p-4 text-sm font-medium leading-relaxed text-[var(--foreground)]">${inlineMd(goal)}</div>` : ""}
          ${restEntries.length ? `<div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 p-4 bg-[var(--sidebar)] ${goal ? "border-t border-[var(--card-border)]" : ""}">
            ${restEntries.map(([k, v]) => `<div class="space-y-1 min-w-0">
              <div class="text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">${esc(k)}</div>
              <div class="text-xs leading-relaxed text-[var(--foreground)]">${inlineMd(v)}</div>
            </div>`).join("")}
          </div>` : ""}
        </div>
      </section>`;
    }

    function renderDecisionsSection(plan, collapsible) {
      if (!plan.decisions || !plan.decisions.length) return "";
      const cards = `<div class="grid grid-cols-1 gap-4">
        ${plan.decisions.map(d => {
          const opts = d.options || [];
          const sel = getSelectedOption(d);
          const changed = isDecisionChanged(d);
          const noteKey = `decision:${d.id}`;
          const hasNote = Boolean(state.notes[noteKey] && state.notes[noteKey].trim());
          const openIds = collapsible ? "sec:decisions" : "";
          const gridCols = opts.length >= 3 ? "grid-cols-1 md:grid-cols-2 xl:grid-cols-3" : "grid-cols-1 md:grid-cols-2";

          const stepChips = (d.affects || []).map(sid => {
            const label = sid.replace(/^step-/, "Step ");
            return `<button type="button" data-jump-step="${esc(sid)}" class="px-1.5 py-0.5 rounded text-xs font-mono border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)] whitespace-nowrap">${esc(label)}</button>`;
          }).join("");

          const selPill = sel
            ? (changed
              ? `<span class="px-2 py-0.5 rounded text-xs font-medium badge-warn whitespace-nowrap">Switched → Option ${esc(sel.id)}</span>`
              : `<span class="px-2 py-0.5 rounded text-xs font-medium badge-core whitespace-nowrap">Default: Option ${esc(sel.id)}</span>`)
            : "";

          const optionsHtml = opts.map(opt => {
            const isSel = sel && sel.id === opt.id;
            const isRec = Boolean(opt.recommended);
            const borderCls = isSel
              ? (isRec ? "border-2 border-[var(--primary)] bg-[var(--background)]" : "border-2 border-[var(--warning)] bg-[var(--background)]")
              : "border border-[var(--border)] bg-[var(--background)] opacity-90 hover:border-[var(--primary)]";
            const radioColor = isSel ? (isRec ? "text-[var(--primary)]" : "text-[var(--warning)]") : "text-[var(--muted-foreground)]";
            const prosHtml = (opt.pros || []).length
              ? `<ul class="space-y-1 text-xs">${opt.pros.map(p => `<li class="flex items-start gap-1.5"><span class="text-[var(--success)] font-bold shrink-0">+</span><span class="leading-snug">${inlineMd(p)}</span></li>`).join("")}</ul>`
              : "";
            const consHtml = (opt.cons || []).length
              ? `<ul class="space-y-1 text-xs">${opt.cons.map(c => `<li class="flex items-start gap-1.5"><span class="text-[var(--error)] font-bold shrink-0">−</span><span class="leading-snug">${inlineMd(c)}</span></li>`).join("")}</ul>`
              : "";
            const flipHtml = !isRec && opt.flipImpact
              ? `<div class="mt-auto px-3 py-2 text-xs bg-[var(--sidebar)] border-t border-[var(--border)] text-[var(--foreground)]"><strong class="text-[var(--warning)]">If chosen:</strong> ${inlineMd(opt.flipImpact)}</div>`
              : "";

            return `<div role="group" aria-label="Option ${esc(opt.id)}: ${esc(opt.title)}" class="text-left rounded-lg overflow-hidden flex flex-col transition-colors ${borderCls}">
              <button type="button" data-select-opt="${esc(d.id)}" data-opt-id="${esc(opt.id)}" aria-pressed="${isSel ? "true" : "false"}" class="w-full px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-left cursor-pointer bg-[var(--sidebar)] hover:bg-[var(--accent)] border-b border-[var(--border)]">
                <span class="flex items-center gap-1.5 min-w-0">
                  <span class="text-sm leading-none ${radioColor}">${isSel ? "●" : "○"}</span>
                  <span class="text-xs font-mono font-semibold text-[var(--muted-foreground)]">Option ${esc(opt.id)}</span>
                  ${isRec ? `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-core">Recommended</span>` : `<span class="px-1.5 py-0.5 rounded text-xs font-medium badge-mech">Alternative</span>`}
                </span>
                <span class="text-xs font-medium ${isSel ? (isRec ? "text-[var(--primary)]" : "text-[var(--warning)]") : "text-[var(--link)]"}">${isSel ? "Selected" : "Select"}</span>
              </button>
              <div class="p-3 space-y-2.5 flex-1 w-full select-text">
                <div class="font-bold text-sm leading-snug text-[var(--foreground)]">${inlineMd(opt.title)}</div>
                ${opt.summary ? `<div class="text-xs leading-relaxed text-[var(--muted-foreground)]">${inlineMd(opt.summary)}</div>` : ""}
                ${(prosHtml || consHtml) ? `<div class="space-y-1.5 pt-1 border-t border-[var(--border)]">${prosHtml}${consHtml}</div>` : ""}
              </div>
              ${flipHtml}
            </div>`;
          }).join("");

          return `<div id="decision-${esc(d.id)}" class="scroll-mt-28 rounded-lg border border-[var(--card-border)] ${changed ? "accent-warning" : "accent-primary"} bg-[var(--card)] overflow-hidden">
            <div class="px-4 py-3 bg-[var(--sidebar)] border-b border-[var(--card-border)] flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2 min-w-0">
                <span class="px-1.5 py-0.5 rounded text-xs font-mono font-semibold badge-core">${esc(d.id)}</span>
                <span class="font-bold text-sm text-[var(--foreground)]">${esc(d.title)}</span>
                ${(d.tags || []).map(decisionTagBadge).join("")}
                ${stepChips ? `<span class="text-xs text-[var(--muted-foreground)] ml-1">Affects:</span>${stepChips}` : ""}
              </div>
              <div class="flex items-center gap-2 shrink-0">
                ${selPill}
                <button type="button" data-note-edit="${esc(noteKey)}" data-open-ids="${esc(openIds)}" class="px-2 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)] text-xs">${hasNote ? "Edit Note" : "+ Note"}</button>
              </div>
            </div>
            ${d.context ? `<div class="px-4 py-2.5 text-xs leading-relaxed text-[var(--foreground)] border-b border-[var(--border)]"><strong class="text-[var(--muted-foreground)] uppercase tracking-wide mr-1.5">Context:</strong>${inlineMd(d.context)}</div>` : ""}
            <div class="grid ${gridCols} gap-3 p-4">${optionsHtml}</div>
            ${renderNoteBlock(noteKey, `Note on ${d.id} (${d.title})...`)}
          </div>`;
        }).join("")}
      </div>`;

      if (collapsible) {
        return `<section class="space-y-3">
          <details data-detail-id="sec:decisions" class="scroll-mt-28 rounded-lg border border-[var(--border)] bg-[var(--sidebar)] overflow-hidden" ${isOpen("sec:decisions", false) ? "open" : ""}>
            <summary class="px-4 py-3 flex items-center justify-between gap-2 hover:bg-[var(--accent)]">
              <div class="flex items-center gap-2.5">
                <span class="chev text-[var(--muted-foreground)]">▸</span>
                <span class="w-1 h-4 rounded-full accent-bar-muted"></span>
                <h2 class="text-sm font-bold text-[var(--foreground)]">Approved Decisions</h2>
                <span class="px-1.5 py-0.5 rounded text-xs badge-mech">${plan.decisions.length}</span>
              </div>
              <span class="text-xs text-[var(--muted-foreground)]">Compare chosen defaults and alternatives</span>
            </summary>
            <div class="p-4 pt-3 border-t border-[var(--border)]">${cards}</div>
          </details>
        </section>`;
      }

      return `<section class="space-y-3">
        ${sectionHeader("accent-bar-primary", "Decisions", `<span class="px-1.5 py-0.5 rounded text-xs badge-core">${plan.decisions.length}</span>`, "Click Select on an option card to confirm or switch before implementation")}
        ${cards}
      </section>`;
    }

    function renderStepBullets(bullets) {
      if (!bullets || !bullets.length) return "";
      const items = bullets.map(b => {
        if (typeof b === "string") return `<li>${inlineMd(b)}</li>`;
        const subHtml = (b.sub && b.sub.length)
          ? `<ul class="list-[circle] pl-5 mt-0.5 space-y-0.5">${b.sub.map(s => `<li>${inlineMd(s)}</li>`).join("")}</ul>`
          : "";
        return `<li>${inlineMd(b.text || "")}${subHtml}</li>`;
      }).join("");
      return `<ul class="list-disc pl-5 text-xs space-y-1 leading-relaxed">${items}</ul>`;
    }

    function getKbCards() {
      return Array.from(app.querySelectorAll("main details[data-kb-card]")).filter(el => {
        let p = el.parentElement;
        while (p && p !== app) {
          if (p.tagName === "DETAILS" && !p.open) return false;
          p = p.parentElement;
        }
        return true;
      });
    }

    function applyKbHighlight() {
      app.querySelectorAll(".kb-active").forEach(el => el.classList.remove("kb-active"));
      const cards = getKbCards();
      if (!cards.length || state.kbIndex < 0) return;
      if (state.kbIndex >= cards.length) state.kbIndex = cards.length - 1;
      const el = cards[state.kbIndex];
      el.classList.add("kb-active");
    }

    function render(opts) {
      if (!(opts && opts.skipSnapshot)) snapshotOpenState();
      const isReview = data.mode === "review";
      const rev = data.review || {};
      const plan = data.plan;

      const verify = data.verify || {};
      let verifyBadge = "";
      if (isReview && verify.status) {
        const cls = verify.status === "pass" ? "badge-test" : verify.status === "fail" ? "badge-risk" : "badge-warn";
        const tip = [verify.cmd, verify.note].filter(Boolean).join(" — ");
        verifyBadge = `<span class="px-2 py-0.5 rounded text-xs font-medium ${cls}" title="${esc(tip)}">Verify: ${esc(verify.status.toUpperCase())}</span>`;
      }

      const fallbackBadge = isReview && !/^difftastic/i.test(data.engine || "")
        ? `<span class="px-2 py-0.5 rounded text-xs badge-warn" title="${esc(data.engine || "")}">git diff fallback</span>`
        : "";

      const issueBadge = data.issue && data.issue.id && data.issue.url
        ? `<a href="${esc(data.issue.url)}" target="_blank" rel="noopener" class="px-2 py-0.5 rounded text-xs font-medium border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)] whitespace-nowrap">${esc(data.issue.id)} ↗</a>`
        : "";

      // Compute reviewed progress across all review diff cards
      let totalDiffCards = 0;
      let reviewedDiffCards = 0;
      if (isReview) {
        const allKeys = new Set();
        for (const step of plan.steps) {
          for (const d of (rev.stepDiffs[step.id] || [])) allKeys.add(diffCardKey(d, step.id));
        }
        for (const d of (rev.drift || [])) allKeys.add(diffCardKey(d, "drift"));
        totalDiffCards = allKeys.size;
        for (const k of allKeys) {
          if (state.reviewed[k]) reviewedDiffCards++;
        }
      }
      const revPct = totalDiffCards > 0 ? Math.round((reviewedDiffCards / totalDiffCards) * 100) : 0;

      const lineStatTitle = "AST-changed line counts from difftastic (reformatting/whitespace ignored); may differ from git diff --shortstat";
      const headerMetrics = isReview
        ? `${rev.totalFiles} files · <span title="${esc(lineStatTitle)}" class="cursor-help"><span class="text-[var(--success)] font-mono">+${rev.totalAdded}</span> <span class="text-[var(--error)] font-mono">-${rev.totalRemoved}</span></span>${totalDiffCards ? ` · <span class="font-mono">${reviewedDiffCards}/${totalDiffCards} reviewed</span>` : ""}${rev.driftFiles ? ` · <span class="px-1.5 py-0.5 rounded text-xs font-medium badge-warn">${rev.driftFiles} drift</span>` : ""}`
        : `${plan.steps.length} steps · ${plan.decisions.length} decisions`;

      const attentionPills = [
        ["focus", "Focus: Core & Risks"],
        ["all", "All"],
        ["tests", "Tests"],
        ...(isReview ? [["drift", "Deviations & Drift"]] : [])
      ].map(([id, label]) => {
        const active = state.attention === id;
        return `<button data-attention="${id}" class="px-2.5 py-1 rounded text-xs font-medium border whitespace-nowrap ${active ? "pill-active" : "border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] hover:bg-[var(--accent)]"}">${esc(label)}</button>`;
      }).join("");

      const deltaHtml = plan.deltaBullets && plan.deltaBullets.length
        ? `<section class="p-4 rounded-lg border border-[var(--card-border)] accent-primary bg-[var(--card)] space-y-1.5">
             <div class="text-sm font-semibold text-[var(--primary)]">${esc(plan.deltaTitle || "Changed since previous revision")}</div>
             <ul class="list-disc pl-5 text-xs space-y-1 text-[var(--foreground)]">${plan.deltaBullets.map(b => `<li>${inlineMd(b)}</li>`).join("")}</ul>
           </section>`
        : "";

      const overviewHtml = renderOverviewSection(plan);

      const driftList = isReview ? (rev.drift || []) : [];
      const showDrift = isReview && driftList.length && state.attention !== "tests";
      const driftHtml = showDrift
        ? `<section class="space-y-3">
             ${sectionHeader("accent-bar-warning", "Scope Drift", `<span class="px-1.5 py-0.5 rounded text-xs font-semibold badge-warn">${driftList.length}</span>`, "Modified files unclaimed by planned steps or untagged/worktree deltas on claimed files")}
             <div class="p-3 rounded-lg border border-[var(--warning)] accent-warning bg-[var(--card)] space-y-2">
               ${driftList.map(d => renderDiffCard(d, "drift", "")).join("")}
             </div>
           </section>`
        : "";

      // Map stepId -> governing decisions for Step -> Decision back-chips
      const stepDecisionsMap = {};
      for (const d of (plan.decisions || [])) {
        for (const sid of (d.affects || [])) {
          if (!stepDecisionsMap[sid]) stepDecisionsMap[sid] = [];
          stepDecisionsMap[sid].push(d);
        }
      }

      const visibleSteps = plan.steps.filter(stepHasAttention);
      const hiddenMechCount = state.attention === "focus"
        ? plan.steps.filter(s => stepImportance(s) === "mechanical").length
        : 0;

      const stepsCardsHtml = visibleSteps.map(step => {
        const imp = stepImportance(step);
        const detailId = `step:${step.id}`;
        const open = isOpen(detailId, stepDefaultOpen(step));
        const sm = isReview ? (rev.stepMeta[step.id] || {}) : {};
        const diffs = isReview ? (rev.stepDiffs[step.id] || []) : [];
        const peeks = !isReview ? (data.peeks[step.id] || []) : [];
        const sAdd = diffs.reduce((a, d) => a + (d.added || 0), 0);
        const sDel = diffs.reduce((a, d) => a + (d.removed || 0), 0);
        const sRev = isReview ? diffs.filter(d => state.reviewed[diffCardKey(d, step.id)]).length : 0;
        const noteKey = `step:${step.id}`;
        const hasNote = Boolean(state.notes[noteKey] && state.notes[noteKey].trim());
        const untouched = sm.untouched || [];
        const govDecisions = stepDecisionsMap[step.id] || [];
        const allPlaceholderTargets = (step.targets || []).length > 0 && step.targets.every(t => String(t.relpath || "").startsWith("<"));

        const commitPills = (sm.commits || []).map(c =>
          `<span class="px-1.5 py-0.5 rounded text-xs font-mono bg-[var(--secondary)] text-[var(--code-foreground)]" title="${esc(c.subject)}">${esc(c.sha)}</span>`
        ).join("");
        const decisionChips = govDecisions.map(d =>
          `<button type="button" data-jump-decision="${esc(d.id)}" title="${esc(d.title)}" class="px-1.5 py-0.5 rounded text-xs font-mono border border-[var(--border)] bg-[var(--background)] text-[var(--link)] hover:bg-[var(--accent)] whitespace-nowrap">${esc(d.id)}</button>`
        ).join("");

        const filesLabel = isReview ? `Changed Files (${diffs.length})` : `Target Files (${peeks.length})`;
        const fileCount = isReview ? diffs.length : peeks.length;
        const allFilesOpen = fileCount >= 2 && (isReview
          ? diffs.every(d => isOpen(`diff:${diffCardKey(d, step.id)}`, false))
          : peeks.every(p => isOpen(`peek:${step.id}:${p.copyLoc}`, false)));
        const stepExpandBtn = fileCount >= 2
          ? `<button type="button" data-step-expand="${esc(step.id)}" data-step-expand-open="${allFilesOpen ? "0" : "1"}" class="px-2 py-0.5 rounded text-xs border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">${allFilesOpen ? "Collapse files" : "Expand files"}</button>`
          : "";

        let innerList = "";
        if (isReview) {
          if (diffs.length) {
            innerList = diffs.map(d => renderDiffCard(d, step.id, detailId)).join("");
          } else if (allPlaceholderTargets) {
            innerList = `<div class="text-xs text-[var(--muted-foreground)]">Session artifact / verification step (no repo diff expected).</div>`;
          } else {
            innerList = `<div class="text-xs text-[var(--muted-foreground)]">No matched diffs for this step.</div>`;
          }
        } else {
          innerList = peeks.length
            ? peeks.map(p => renderPeekCard(p, step.id)).join("")
            : (allPlaceholderTargets ? `<div class="text-xs text-[var(--muted-foreground)]">Session artifact / verification step (no repo diff expected).</div>` : "");
        }

        return `<details data-detail-id="${esc(detailId)}" data-note-key="${esc(noteKey)}" data-open-ids="${esc(detailId)}" data-kb-card="step" class="scroll-mt-28 rounded-lg border overflow-hidden ${stepCardClasses(imp)}" ${open ? "open" : ""}>
          <summary class="px-4 py-3 flex flex-wrap items-center justify-between gap-2 hover:bg-[var(--accent)]">
            <div class="flex flex-wrap items-center gap-2 min-w-0">
              <span class="chev text-[var(--muted-foreground)]">▸</span>
              <span class="text-xs font-semibold text-[var(--muted-foreground)]">Step ${step.num}</span>
              <span class="${imp === "mechanical" ? "font-medium text-sm" : "font-semibold text-sm"}">${esc(step.title)}</span>
              ${(step.tags || []).map(tagBadge).join("")}
              ${decisionChips}
              ${step.deviation ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Deviation</span>` : ""}
              ${untouched.length ? `<span class="px-1.5 py-0.5 rounded text-xs badge-warn">Untouched (${untouched.length})</span>` : ""}
              ${commitPills}
            </div>
            <div class="flex items-center gap-2 text-xs shrink-0">
              ${isReview ? `<span class="font-mono text-[var(--success)]">+${sAdd}</span><span class="font-mono text-[var(--error)]">-${sDel}</span><span class="text-[var(--muted-foreground)]">${diffs.length} file(s)${diffs.length ? ` · ${sRev}/${diffs.length} reviewed` : ""}</span>` : `<span class="text-[var(--muted-foreground)]">${peeks.length} target(s)</span>`}
              <button type="button" data-note-edit="${esc(noteKey)}" data-open-ids="${esc(detailId)}" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--background)] hover:bg-[var(--accent)]">${hasNote ? "Edit Note" : "+ Note"}</button>
            </div>
          </summary>
          <div class="px-4 pb-4 pt-3 border-t border-[var(--card-border)] space-y-3">
            ${renderStepBullets(step.bullets)}
            ${step.risk ? `<div class="px-3 py-2 rounded text-xs badge-risk"><strong>Risk:</strong> ${inlineMd(step.risk)}</div>` : ""}
            ${step.deviation ? `<div class="px-3 py-2 rounded text-xs badge-warn"><strong>Deviation:</strong> ${inlineMd(step.deviation)}</div>` : ""}
            ${untouched.length ? `<div class="px-3 py-2 rounded text-xs badge-warn"><strong>Planned but Untouched:</strong> ${untouched.map(u => `<code class="font-mono">${esc(u)}</code>`).join(", ")}</div>` : ""}
            ${renderNoteBlock(noteKey, `Feedback for Step ${step.num}...`)}
            <div class="space-y-2 pt-2 border-t border-[var(--border)]">
              <div class="flex items-center justify-between gap-2">
                <div class="text-xs font-semibold uppercase tracking-wide text-[var(--muted-foreground)]">${filesLabel}</div>
                ${stepExpandBtn}
              </div>
              <div class="space-y-1.5">${innerList}</div>
            </div>
          </div>
        </details>`;
      }).join("");

      const hiddenNotice = hiddenMechCount > 0
        ? `<div class="px-3 py-2 rounded border border-[var(--border)] bg-[var(--sidebar)] text-xs text-[var(--muted-foreground)] flex flex-wrap items-center justify-between gap-2">
             <span>${hiddenMechCount} mechanical step(s) hidden in Focus mode.</span>
             <button type="button" data-attention="all" class="px-2 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--link)] hover:bg-[var(--accent)] font-medium">Show All</button>
           </div>`
        : "";

      const stepsSectionTitle = isReview ? "Changes by Step" : "Execution Steps";
      const stepsSectionSub = isReview ? "Click any file for AST diff" : "Click any target for source peek";
      const stepsSectionHtml = `<section class="space-y-3">
        ${sectionHeader("accent-bar-primary", stepsSectionTitle, `<span class="px-1.5 py-0.5 rounded text-xs badge-mech">${visibleSteps.length}</span>`, stepsSectionSub)}
        <div class="space-y-3">${stepsCardsHtml || `<div class="p-4 rounded border border-[var(--border)] text-xs text-[var(--muted-foreground)]">No steps match the current filter.</div>`}${hiddenNotice}</div>
      </section>`;

      const mainSectionsHtml = isReview
        ? [overviewHtml, driftHtml, stepsSectionHtml, renderDecisionsSection(plan, true)].join("\n")
        : [deltaHtml, overviewHtml, renderDecisionsSection(plan, false), stepsSectionHtml].join("\n");

      const changedCount = (data.plan.decisions || []).filter(isDecisionChanged).length;
      const noteCount = Object.values(state.notes).filter(v => v && v.trim()).length;

      app.innerHTML = `
        <header class="sticky-top border-b border-[var(--card-border)]">
          <div class="px-3 py-2 sm:px-6 sm:py-3 space-y-1.5 sm:space-y-2.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2 min-w-0">
                <span class="px-2 py-0.5 rounded text-xs font-bold ${isReview ? "badge-test" : "badge-core"}">${isReview ? "REVIEW" : "PLAN"}</span>
                ${issueBadge}
                <h1 class="text-base font-bold tracking-tight truncate">${esc(plan.title)}</h1>
                ${fallbackBadge}
                ${verifyBadge}
              </div>
              <div class="flex items-center gap-2 text-xs text-[var(--muted-foreground)]">${headerMetrics}</div>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-1.5">${attentionPills}</div>
              <div class="flex items-center gap-1.5 text-xs">
                ${isReview ? `<button data-diffview="split" class="px-2 py-1 rounded border ${state.diffView === "split" ? "pill-active" : "border-[var(--border)] bg-[var(--card)]"}">Split</button>
                <button data-diffview="unified" class="px-2 py-1 rounded border ${state.diffView === "unified" ? "pill-active" : "border-[var(--border)] bg-[var(--card)]"}">Unified</button>` : ""}
                <button data-expand="1" class="px-2 py-1 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Expand All</button>
                <button data-expand="0" class="px-2 py-1 rounded border border-[var(--border)] bg-[var(--card)] hover:bg-[var(--accent)]">Collapse All</button>
              </div>
            </div>
          </div>
          ${isReview && totalDiffCards > 0 ? `<div class="progress-track" title="${reviewedDiffCards} of ${totalDiffCards} files reviewed (${revPct}%)"><div class="progress-fill" style="width:${revPct}%"></div></div>` : ""}
        </header>

        <main class="px-3 sm:px-6 py-5 sm:py-6 space-y-8">
          ${mainSectionsHtml}
        </main>

        <footer class="sticky-bot border-t border-[var(--card-border)] px-3 py-2 sm:px-6 sm:py-2.5 flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <button data-verdict="approve" class="px-2.5 py-1 rounded border font-medium ${state.verdict === "approve" ? "badge-test border-[var(--success)]" : "border-[var(--border)] bg-[var(--background)]"}">Approve</button>
            <button data-verdict="changes" class="px-2.5 py-1 rounded border font-medium ${state.verdict === "changes" ? "badge-risk border-[var(--error)]" : "border-[var(--border)] bg-[var(--background)]"}">Request Changes</button>
            <span class="text-[var(--muted-foreground)]">${changedCount} decision(s) changed · ${noteCount} note(s)</span>
            <button type="button" id="kb-help-btn" class="px-1.5 py-0.5 rounded border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] hover:bg-[var(--accent)]" title="Shortcuts: j/k cycle, Enter open/close, x mark reviewed, n note, d Split/Unified">?</button>
          </div>
          <button id="copy-feedback-btn" class="px-3 py-1.5 rounded text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]">${state.copiedFeedback ? "Copied ✓" : "Copy Feedback for Chat"}</button>
        </footer>

        ${state.helpOpen ? `<div class="fixed bottom-14 left-4 z-50 rounded-lg border border-[var(--border)] bg-[var(--card)] p-3 text-xs space-y-1 shadow-lg">
          <div class="font-semibold text-[var(--foreground)] mb-1">Keyboard Shortcuts</div>
          <div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">j</kbd> / <kbd class="px-1 rounded bg-[var(--secondary)] font-mono">k</kbd> Next / previous card</div>
          <div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">Enter</kbd> Expand / collapse active card</div>
          ${isReview ? `<div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">x</kbd> Toggle reviewed on active file</div>` : ""}
          <div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">n</kbd> Add / edit note on active card</div>
          ${isReview ? `<div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">d</kbd> Toggle Split / Unified diff</div>` : ""}
          <div><kbd class="px-1 rounded bg-[var(--secondary)] font-mono">Esc</kbd> Close dialog</div>
        </div>` : ""}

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

      // Handlers
      app.querySelectorAll("[data-stop-prop]").forEach(el => {
        el.addEventListener("click", ev => ev.stopPropagation());
      });
      app.querySelectorAll("[data-toggle-reviewed]").forEach(cb => cb.addEventListener("change", ev => {
        ev.stopPropagation();
        const key = cb.getAttribute("data-toggle-reviewed");
        if (cb.checked) state.reviewed[key] = true;
        else delete state.reviewed[key];
        saveDraft();
        render();
      }));
      app.querySelectorAll("[data-expand-diff]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        state.fullDiff[btn.getAttribute("data-expand-diff")] = true;
        render();
      }));
      app.querySelectorAll("[data-step-expand]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        const sid = btn.getAttribute("data-step-expand");
        const open = btn.getAttribute("data-step-expand-open") === "1";
        snapshotOpenState();
        const step = plan.steps.find(s => s.id === sid);
        if (step) {
          if (isReview) {
            for (const d of (rev.stepDiffs[sid] || [])) state.openMap[`diff:${diffCardKey(d, sid)}`] = open;
          } else {
            for (const p of (data.peeks[sid] || [])) state.openMap[`peek:${sid}:${p.copyLoc}`] = open;
          }
        }
        render({ skipSnapshot: true });
      }));
      app.querySelectorAll("[data-attention]").forEach(btn => btn.addEventListener("click", () => {
        state.attention = btn.getAttribute("data-attention");
        for (const k of Object.keys(state.openMap)) {
          if (k.startsWith("step:")) delete state.openMap[k];
        }
        state.kbIndex = -1;
        render({ skipSnapshot: true });
      }));
      app.querySelectorAll("[data-diffview]").forEach(btn => btn.addEventListener("click", () => {
        state.diffView = btn.getAttribute("data-diffview");
        render();
      }));
      app.querySelectorAll("[data-expand]").forEach(btn => btn.addEventListener("click", () => {
        const open = btn.getAttribute("data-expand") === "1";
        app.querySelectorAll("main details").forEach(d => {
          d.open = open;
          const id = d.getAttribute("data-detail-id");
          if (id) state.openMap[id] = open;
        });
      }));
      app.querySelectorAll("[data-select-opt]").forEach(btn => btn.addEventListener("click", () => {
        const did = btn.getAttribute("data-select-opt");
        const oid = btn.getAttribute("data-opt-id");
        state.selectedOption[did] = oid;
        const anyChanged = (data.plan.decisions || []).some(isDecisionChanged);
        if (anyChanged) state.verdict = "changes";
        else if (!state.manualVerdict) state.verdict = "approve";
        saveDraft();
        render();
      }));
      app.querySelectorAll("[data-jump-step]").forEach(btn => btn.addEventListener("click", () => {
        const sid = btn.getAttribute("data-jump-step");
        snapshotOpenState();
        const targetStep = (plan.steps || []).find(s => s.id === sid);
        if (state.attention !== "all" && targetStep && !stepHasAttention(targetStep)) state.attention = "all";
        state.openMap[`step:${sid}`] = true;
        render({ skipSnapshot: true });
        const target = app.querySelector(`details[data-detail-id="${CSS.escape("step:" + sid)}"]`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      }));
      app.querySelectorAll("[data-jump-decision]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        const did = btn.getAttribute("data-jump-decision");
        snapshotOpenState();
        if (isReview) state.openMap["sec:decisions"] = true;
        render({ skipSnapshot: true });
        const target = document.getElementById(`decision-${did}`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      }));
      app.querySelectorAll("[data-verdict]").forEach(btn => btn.addEventListener("click", () => {
        state.verdict = btn.getAttribute("data-verdict");
        state.manualVerdict = true;
        saveDraft();
        render();
      }));
      app.querySelectorAll("[data-copy]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        copyText(btn.getAttribute("data-copy"), btn);
      }));
      app.querySelectorAll("[data-note-edit]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        snapshotOpenState();
        const openIds = (btn.getAttribute("data-open-ids") || "").split(",").filter(Boolean);
        for (const id of openIds) state.openMap[id] = true;
        state.editingNote = btn.getAttribute("data-note-edit");
        render({ skipSnapshot: true });
        const inp = app.querySelector("[data-note-input]");
        if (inp) {
          inp.focus();
          inp.scrollIntoView({ block: "nearest" });
        }
      }));
      app.querySelectorAll("[data-note-save]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        const key = btn.getAttribute("data-note-save");
        const inp = app.querySelector(`[data-note-input="${CSS.escape(key)}"]`);
        if (inp) {
          const val = inp.value.trim();
          if (val) state.notes[key] = val;
          else delete state.notes[key];
          saveDraft();
        }
        state.editingNote = null;
        render();
      }));
      app.querySelectorAll("[data-note-cancel]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        state.editingNote = null;
        render();
      }));
      app.querySelectorAll("[data-note-del]").forEach(btn => btn.addEventListener("click", ev => {
        ev.preventDefault(); ev.stopPropagation();
        delete state.notes[btn.getAttribute("data-note-del")];
        saveDraft();
        render();
      }));
      app.querySelectorAll("[data-note-input]").forEach(inp => inp.addEventListener("keydown", ev => {
        ev.stopPropagation();
        if (ev.key === "Enter") {
          const key = inp.getAttribute("data-note-input");
          const val = inp.value.trim();
          if (val) state.notes[key] = val;
          else delete state.notes[key];
          saveDraft();
          state.editingNote = null;
          render();
        } else if (ev.key === "Escape") {
          state.editingNote = null;
          render();
        }
      }));
      const kh = document.getElementById("kb-help-btn");
      if (kh) kh.addEventListener("click", () => { state.helpOpen = !state.helpOpen; render(); });
      const cf = document.getElementById("copy-feedback-btn");
      if (cf) cf.addEventListener("click", () => {
        state.feedbackText = buildFeedbackMarkdown();
        state.modalOpen = true;
        state.copiedFeedback = true;
        if (copiedTimer) clearTimeout(copiedTimer);
        copiedTimer = setTimeout(() => {
          state.copiedFeedback = false;
          const btn = document.getElementById("copy-feedback-btn");
          if (btn) btn.textContent = "Copy Feedback for Chat";
        }, 1500);
        copyText(state.feedbackText, null);
        render();
        const ta = document.getElementById("feedback-ta");
        if (ta) ta.select();
      });
      const cm = document.getElementById("close-modal-btn");
      if (cm) cm.addEventListener("click", () => { state.modalOpen = false; render(); });

      applyKbHighlight();
    }

    document.addEventListener("keydown", ev => {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const tag = (ev.target && ev.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (ev.target && ev.target.isContentEditable)) return;
      if (ev.key === "Escape") {
        if (state.modalOpen || state.helpOpen) {
          state.modalOpen = false;
          state.helpOpen = false;
          render();
        }
        return;
      }
      if (state.modalOpen) return;
      const cards = getKbCards();
      if (ev.key === "j" && cards.length) {
        ev.preventDefault();
        state.kbIndex = Math.min(cards.length - 1, state.kbIndex + 1);
        applyKbHighlight();
        cards[state.kbIndex].scrollIntoView({ behavior: "smooth", block: "nearest" });
      } else if (ev.key === "k" && cards.length) {
        ev.preventDefault();
        state.kbIndex = Math.max(0, state.kbIndex - 1);
        applyKbHighlight();
        cards[state.kbIndex].scrollIntoView({ behavior: "smooth", block: "nearest" });
      } else if (ev.key === "Enter" && state.kbIndex >= 0 && cards[state.kbIndex]) {
        if (tag === "BUTTON" || tag === "A") return;
        ev.preventDefault();
        const el = cards[state.kbIndex];
        el.open = !el.open;
        const id = el.getAttribute("data-detail-id");
        if (id) state.openMap[id] = el.open;
      } else if (ev.key === "x" && data.mode === "review" && state.kbIndex >= 0 && cards[state.kbIndex]) {
        const diffKey = cards[state.kbIndex].getAttribute("data-diff-key");
        if (diffKey) {
          ev.preventDefault();
          if (state.reviewed[diffKey]) delete state.reviewed[diffKey];
          else state.reviewed[diffKey] = true;
          saveDraft();
          render();
        }
      } else if (ev.key === "n" && state.kbIndex >= 0 && cards[state.kbIndex]) {
        const nk = cards[state.kbIndex].getAttribute("data-note-key");
        if (nk) {
          ev.preventDefault();
          snapshotOpenState();
          const openIds = (cards[state.kbIndex].getAttribute("data-open-ids") || "").split(",").filter(Boolean);
          for (const id of openIds) state.openMap[id] = true;
          state.editingNote = nk;
          render({ skipSnapshot: true });
          const inp = app.querySelector("[data-note-input]");
          if (inp) {
            inp.focus();
            inp.scrollIntoView({ block: "nearest" });
          }
        }
      } else if (ev.key === "d" && data.mode === "review") {
        ev.preventDefault();
        state.diffView = state.diffView === "split" ? "unified" : "split";
        render();
      } else if (ev.key === "?") {
        ev.preventDefault();
        state.helpOpen = !state.helpOpen;
        render();
      }
    });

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
            {
                "id": d.id,
                "title": d.title,
                "tags": d.tags,
                "context": d.context,
                "affects": d.affects,
                "options": [
                    {
                        "id": o.id,
                        "title": o.title,
                        "summary": o.summary,
                        "recommended": o.recommended,
                        "pros": o.pros,
                        "cons": o.cons,
                        "flipImpact": o.flip_impact,
                    }
                    for o in d.options
                ],
            }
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
                "targets": [
                    {
                        "label": t.label,
                        "relpath": t.relpath,
                        "startLine": t.start_line,
                        "endLine": t.end_line,
                        "isNew": t.is_new,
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


def _extract_sres_id(text: str, allow_compact: bool = False) -> str | None:
    if not text:
        return None
    pat = r"(?:^|[/\-_])sres?-(\d+)(?:$|[/\-_])" if allow_compact else r"\bSRES?-(\d+)\b"
    m = re.search(pat, text, re.IGNORECASE)
    if not m:
        return None
    return f"SRES-{int(m.group(1))}"


def detect_linear_issue(
    plan: ParsedPlan,
    repo: Path,
    explicit: str | None = None,
    commits: list[dict[str, Any]] | None = None,
) -> dict[str, str] | None:
    candidates: list[tuple[str, bool]] = []
    if explicit:
        candidates.append((explicit, True))
    meta = plan.meta or {}
    for k in ("issue", "linear"):
        if meta.get(k):
            candidates.append((meta[k], True))
    candidates.append((plan.title, False))
    for k, v in meta.items():
        if k not in ("issue", "linear"):
            candidates.append((v, False))
    br = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo)
    if br.returncode == 0:
        branch = br.stdout.decode("utf-8", errors="replace").strip()
        if branch and branch != "HEAD":
            candidates.append((branch, True))
    if commits:
        for c in commits:
            candidates.append((c.get("subject", ""), False))

    for text, allow_compact in candidates:
        issue_id = _extract_sres_id(text, allow_compact=allow_compact)
        if issue_id:
            return {"id": issue_id, "url": f"https://linear.app/sres/issue/{issue_id}"}
    return None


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
    issue: str | None = None,
) -> dict[str, Any]:
    plan = parse_plan_markdown(plan_path.read_text(encoding="utf-8"), repo)
    gh_base = git_remote_github_base(repo)
    if mode == "plan":
        issue_obj = detect_linear_issue(plan, repo, explicit=issue, commits=None)
        return {
            "mode": "plan",
            "engine": f"source peeks ({plan_ref or 'worktree'})",
            "issue": issue_obj,
            "plan": plan_to_dict(plan),
            "peeks": build_peeks(plan, repo, plan_ref, gh_base),
            "verify": {},
        }
    difft_cmd, engine_ver = resolve_difft_cmd(repo)
    base = base_rev or resolve_default_base(repo)
    head = head_rev or resolve_default_head(repo)
    review, commits = build_review_data(plan, repo, base, head, difft_cmd, gh_base)
    issue_obj = detect_linear_issue(plan, repo, explicit=issue, commits=commits)
    return {
        "mode": "review",
        "engine": engine_ver,
        "issue": issue_obj,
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
        old_file = repo / "sres_emulator/src/common/old_name.rs"
        old_file.write_text("pub fn moved() -> u8 {\n    1\n}\n", encoding="utf-8")
        bin_file = repo / "asset.bin"
        bin_file.write_bytes(b"\x00\x01\x02\x03")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "base"], cwd=repo, check=True)
        base_sha = git_rev_parse(repo, "HEAD")
        assert base_sha

        # Tagged [step-1] commit modifying rs_file, fmt_file (formatting only), and an unlisted file
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    let y = x + 2;\n    let z = y * 3;\n    z\n}\n", encoding="utf-8")
        fmt_file.write_text("pub fn id(a: u8) -> u8 {\n    a+1\n}\n", encoding="utf-8")
        (repo / "unlisted.txt").write_text("outside targets\n", encoding="utf-8")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "[step-1]: update step logic"], cwd=repo, check=True)

        # Drift commit + binary change + git mv rename
        (repo / "extra.txt").write_text("unplanned </script> <b>tag</b>\u2028next\n", encoding="utf-8")
        bin_file.write_bytes(b"\x00\x01\x02\x03\x04\x05")
        run_cmd(["git", "mv", "sres_emulator/src/common/old_name.rs", "sres_emulator/src/common/new_name.rs"], cwd=repo, check=True)
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "untagged drift commit"], cwd=repo, check=True)

        # Second non-contiguous [step-1] commit touching rs_file (should merge to 1 entry)
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    let y = x + 4;\n    let z = y * 3;\n    z\n}\n", encoding="utf-8")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "[step-1]: tweak step constant"], cwd=repo, check=True)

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

> [!NOTE]
> **Changed since ignored**
> - Should not hijack delta after L0.

### Decisions

| # | Decision | Planned Default | Rejected Alternative & Flip Impact |
|---|---|---|---|
| **D1** | Binding `a\\|b` | **Commit tags** — uses `[step-N]` | *Path fallback* (`foo|bar`). Flip: shared diffs. |

## L1 · Semantic Steps

### Step 1 (`#step-1`): Update bus step `[Core]`
- Now: adds 1 → Change: adds 2 and multiplies by 3.
  - Sub detail one with `code`
  - Sub detail two
- **Risk**: Wrap overflow → verified by `tests`.
- **Targets**: [mod.rs](file://{rs_file}#L1-L4), [fmt.rs](file://{fmt_file}#L1-L3), `sres_emulator/src/main_bus/new.rs` *(new)*

### Step 2 (`#step-2`): Untouched step `[Mechanical]`
- Placeholder step that stays untouched.
- **Targets**: `sres_emulator/src/apu/mod.rs`
""",
            encoding="utf-8",
        )

        # 1. Test parser + plan mode (inline MD preserved, delta quote scoped, nested bullets, pipe table escapes, copyLoc end_line)
        plan_payload = build_payload(plan_md, "plan", repo, plan_ref=base_sha)
        p = plan_payload["plan"]
        assert p["deltaBullets"] == ["Narrowed scope to `step`."], p["deltaBullets"]
        assert p["deltaTitle"] == "Changed since v1", p["deltaTitle"]
        assert len(p["decisions"]) == 1 and p["decisions"][0]["id"] == "D1"
        legacy_opts = p["decisions"][0]["options"]
        assert len(legacy_opts) == 2 and legacy_opts[0]["recommended"] is True
        assert legacy_opts[0]["summary"] == "uses `[step-N]`", legacy_opts[0]
        assert legacy_opts[1]["id"] == "B" and legacy_opts[1]["flipImpact"] == "shared diffs.", legacy_opts
        assert "foo|bar" in legacy_opts[1]["title"], legacy_opts[1]
        assert p["steps"][0]["bullets"] == [
            {
                "text": "Now: adds 1 → Change: adds 2 and multiplies by 3.",
                "sub": ["Sub detail one with `code`", "Sub detail two"],
            }
        ], p["steps"][0]["bullets"]
        assert p["steps"][0]["risk"] == "Wrap overflow → verified by `tests`.", p["steps"][0]["risk"]
        assert plan_payload["peeks"]["step-1"][0]["copyLoc"] == "sres_emulator/src/main_bus/mod.rs:1-4", plan_payload["peeks"]["step-1"][0]["copyLoc"]
        assert plan_payload["peeks"]["step-1"][0]["status"] == "ok"
        assert plan_payload["peeks"]["step-1"][2]["status"] == "new"
        assert "layers" not in plan_payload and "layers" not in p["steps"][0]

        # Test parse_targets balanced parens URL
        paren_targets = parse_targets(f"[fn](file://{repo}/sres_emulator/src/foo(1).rs#L2-L5), `dir with space/a.rs`", repo)
        assert paren_targets[0].relpath == "sres_emulator/src/foo(1).rs", paren_targets
        assert paren_targets[0].start_line == 2 and paren_targets[0].end_line == 5, paren_targets
        assert paren_targets[1].relpath == "dir with space/a.rs", paren_targets

        # Also test structured #### DN multi-option parsing (semicolons in backticks/parens, missing Recommended fallback)
        struct_plan = parse_plan_markdown(
            """# Struct Test

## L0 · Review Header

- **Goal**: Test structured decisions.

### Decisions

#### D1: Storage Layout `[Hard to Reverse]`
- **Context**: Needs fast reads and `compact` saves.
- **Affects**: Step 1, Step 2
- **Option A (`Recommended`)**: **Flat array** — Fixed-size struct array.
  - **Pros**: Cache-friendly (no ptr; fast); `a; b` zero alloc
  - **Cons**: Fixed capacity
- **Option B**: **Vec heap** — Growable vector.
  - **Pros**: Dynamic size
  - **Cons**: Heap indirection
  - **Flip impact**: Update save format and `Step 1`.
- **Option C**: **Bitfield** — Packed representation.
  - **Pros**: Smallest snapshot
  - **Cons**: Complex accessors
  - **Flip impact**: Rewrite Step 1 and Step 2 helpers.

#### D2: Fallback Default
- **Option A**: **First** — No explicit recommended tag.
- **Option B**: **Second** — Alternative.

## L1 · Semantic Steps

### Step 1 (`#step-1`): Implement layout `[Core]`
- **Targets**: `sres_emulator/src/main_bus/mod.rs`
""",
            repo,
        )
        assert len(struct_plan.decisions) == 2
        sd = struct_plan.decisions[0]
        assert sd.id == "D1" and sd.tags == ["Hard to Reverse"]
        assert sd.context == "Needs fast reads and `compact` saves."
        assert sd.affects == ["step-1", "step-2"], sd.affects
        assert [o.id for o in sd.options] == ["A", "B", "C"]
        assert sd.options[0].recommended is True
        assert sd.options[0].pros == ["Cache-friendly (no ptr; fast)", "`a; b` zero alloc"], sd.options[0].pros
        assert sd.options[1].flip_impact == "Update save format and `Step 1`."
        assert sd.options[2].cons == ["Complex accessors"]
        assert struct_plan.decisions[1].options[0].recommended is True
        assert len(p["steps"]) == 2
        assert p["steps"][0]["tags"] == ["Core"]
        assert p["steps"][0]["targets"][2]["isNew"] is True
        assert normalize_relpath(".agents/rules/plan-style.md", repo) == ".agents/rules/plan-style.md"
        assert normalize_relpath(f"file://{repo}/.agents/skills/linear/SKILL.md", repo) == ".agents/skills/linear/SKILL.md"

        # 2. Test synthetic difft JSON normalization (unordered chunks, adjacent merge, UTF-8 byte offsets, EOF sentinel)
        syn = {
            "language": "Rust",
            "status": "changed",
            "aligned_lines": [[0, 0], [1, 1], [2, 2]],
            "chunks": [[
                {"rhs": {"line_number": 1, "changes": [{"start": 0, "end": 1}, {"start": 1, "end": 2}]}},
                {"lhs": {"line_number": 0, "changes": [{"start": 0, "end": 3}]}},
            ]],
        }
        kind, lang, rows, add_n, del_n = parse_difft_json(syn, ["abc", "def"], ["abc", "xy"])
        assert kind == "difft" and lang == "Rust" and add_n == 1 and del_n == 1
        assert len(rows) == 2, f"EOF sentinel leaked: {rows}"
        assert rows[1]["rhs"]["segs"][0] == {"t": "xy", "c": True}, rows[1]

        utf8_syn = {
            "language": "Text",
            "status": "changed",
            "aligned_lines": [[0, 0], [1, 0]],
            "chunks": [[
                {"lhs": {"line_number": 0, "changes": [{"start": 4, "end": 7}]}},
                {"rhs": {"line_number": 0, "changes": [{"start": 4, "end": 7}]}},
            ]],
        }
        _, _, urows, _, _ = parse_difft_json(utf8_syn, ["→ foo"], ["→ bar"])
        assert all(not (r.get("lhs") is None and r.get("rhs") is None) for r in urows), urows
        assert urows[0]["lhs"]["segs"] == [{"t": "→ ", "c": False}, {"t": "foo", "c": True}], urows[0]["lhs"]["segs"]
        assert urows[0]["rhs"]["segs"] == [{"t": "→ ", "c": False}, {"t": "bar", "c": True}], urows[0]["rhs"]["segs"]

        # 3. Test review mode (commit binding, non-contiguous merge, AST unchanged, binary, drift, rename, outsideTargets, untouched)
        rev_payload = build_payload(plan_md, "review", repo, base_rev=base_sha, head_rev="HEAD", verify_status="pass", verify_note="all green")
        rev = rev_payload["review"]
        assert rev["bindingMode"] == "commit-tagged", rev["bindingMode"]
        assert "commits" not in rev and "layers" not in rev_payload
        assert rev["stepMeta"]["step-1"]["binding"] == "commit"
        rs_entries = [d for d in rev["stepDiffs"]["step-1"] if d["relpath"] == "sres_emulator/src/main_bus/mod.rs"]
        assert len(rs_entries) == 1, rs_entries
        unlisted_entry = next(d for d in rev["stepDiffs"]["step-1"] if d["relpath"] == "unlisted.txt")
        assert unlisted_entry.get("outsideTargets") is True, unlisted_entry
        assert rev["stepMeta"]["step-2"]["untouched"] == ["sres_emulator/src/apu/mod.rs"]
        drift_by_path = {d["relpath"]: d for d in rev["drift"]}
        assert set(drift_by_path) == {"extra.txt", "asset.bin", "sres_emulator/src/common/new_name.rs"}, set(drift_by_path)
        assert drift_by_path["sres_emulator/src/common/new_name.rs"]["changeType"] == "R"
        assert drift_by_path["sres_emulator/src/common/new_name.rs"]["oldPath"] == "sres_emulator/src/common/old_name.rs"
        assert drift_by_path["asset.bin"]["kind"] == "binary"
        difft_available = resolve_difft_cmd(repo)[0] is not None
        if difft_available:
            s1_by_path = {d["relpath"]: d for d in rev["stepDiffs"]["step-1"]}
            assert s1_by_path["sres_emulator/src/main_bus/mod.rs"]["kind"] == "difft"
            assert s1_by_path["sres_emulator/src/common/fmt.rs"]["kind"] == "ast_unchanged"
            assert drift_by_path["extra.txt"]["kind"] == "difft", drift_by_path["extra.txt"]["kind"]

        # 3b. Worktree edit on a commit-claimed file must surface in drift as untagged/worktree delta
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    let y = x + 99;\n    let z = y * 3;\n    z\n}\n", encoding="utf-8")
        wt_payload = build_payload(plan_md, "review", repo, base_rev=base_sha, head_rev="WORKTREE")
        wt_deltas = [d for d in wt_payload["review"]["drift"] if d.get("driftReason") == "untagged/worktree delta"]
        assert any(d["relpath"] == "sres_emulator/src/main_bus/mod.rs" for d in wt_deltas), wt_deltas
        run_cmd(["git", "checkout", "--", "sres_emulator/src/main_bus/mod.rs"], cwd=repo, check=True)

        # 3c. Merge commit files are visible via -m --first-parent
        run_cmd(["git", "checkout", "-b", "topic"], cwd=repo, check=True)
        (repo / "merged.txt").write_text("from topic branch\n", encoding="utf-8")
        run_cmd(["git", "add", "merged.txt"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "topic change"], cwd=repo, check=True)
        run_cmd(["git", "checkout", "main"], cwd=repo, check=True)
        run_cmd(["git", "merge", "--no-ff", "topic", "-m", "merge topic"], cwd=repo, check=True)
        m_commits = list_commits(repo, base_sha, "HEAD")
        assert "merged.txt" in m_commits[-1]["files"], m_commits[-1]

        # 4. Test path-fallback binding (no [step-N] tags)
        run_cmd(["git", "reset", "--hard", base_sha], cwd=repo, check=True)
        rs_file.write_text("pub fn step(x: u32) -> u32 {\n    x + 9\n}\n", encoding="utf-8")
        run_cmd(["git", "add", "-A"], cwd=repo, check=True)
        run_cmd(["git", "commit", "-m", "plain untagged commit"], cwd=repo, check=True)
        fb_payload = build_payload(plan_md, "review", repo, base_rev=base_sha, head_rev="HEAD")
        assert fb_payload["review"]["bindingMode"] == "path-fallback"
        assert len(fb_payload["review"]["stepDiffs"]["step-1"]) == 1

        # 5. Test Linear issue detection
        assert detect_linear_issue(ParsedPlan(title="Fix bug (SRES-42)"), repo) == {
            "id": "SRES-42",
            "url": "https://linear.app/sres/issue/SRES-42",
        }
        assert detect_linear_issue(ParsedPlan(title="Legacy SRE-7 alias"), repo) == {
            "id": "SRES-7",
            "url": "https://linear.app/sres/issue/SRES-7",
        }
        assert _extract_sres_id("sres2", allow_compact=True) is None
        assert _extract_sres_id("sres-42-fix", allow_compact=True) == "SRES-42"
        assert _extract_sres_id("feat/sres-42", allow_compact=True) == "SRES-42"
        assert detect_linear_issue(ParsedPlan(title="No ticket here"), repo) is None

        # 6. Test HTML escaping, colgroup, noise removal & generative_ui hygiene
        rendered = render_html(rev_payload)
        m = re.search(r'<script id="plan-data" type="application/json">(.*?)</script>', rendered, re.DOTALL)
        assert m is not None
        json_blob = m.group(1)
        assert "</script>" not in json_blob
        assert "\\u003c/script\\u003e" in json_blob
        sep_escaped = json_safe_for_script("a\u2028b\u2029c")
        assert "\u2028" not in sep_escaped and "\u2029" not in sep_escaped
        assert "\\u2028" in sep_escaped and "\\u2029" in sep_escaped
        loaded = json.loads(json_blob)
        assert loaded["plan"]["title"] == "Sample </script> Plan"
        assert ":root" not in rendered
        assert "<colgroup>" in rendered
        assert "data-layer" not in rendered
        assert "SRES_LAYERS" not in rendered
        assert "data-attention" in rendered
        assert "commit-tagged" not in rendered.split('<script id="plan-data"')[0]
        assert "data.engine" in rendered and "git diff fallback" in rendered
        assert "all green" in json_blob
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

            hl_match = re.search(r"// @hl-start\s*(.*?)\s*// @hl-end", js_blocks[0], re.DOTALL)
            assert hl_match is not None, "missing @hl-start/@hl-end markers"
            hl_test = (
                hl_match.group(1)
                + "\n"
                + r"""
const rustOut = renderSegs(
  [{ t: "pub fn foo() -> DebugEventCollectorRef<", c: false }, { t: "MainBusEvent", c: true }, { t: "> {}", c: false }],
  "diff-tok-add",
  detectLang("src/dma.rs", "Rust")
);
if (!rustOut.includes("syn-kw") || !rustOut.includes("syn-ty") || !rustOut.includes("diff-tok-add") || !rustOut.includes("&lt;") || !rustOut.includes("&gt;")) {
  throw new Error("Rust highlight test failed: " + rustOut);
}
const pyOut = renderHighlightedLine('def run(x="hi & bye"): # note', detectLang("a.py", ""));
if (!pyOut.includes("syn-kw") || !pyOut.includes("syn-fn") || !pyOut.includes("syn-str") || !pyOut.includes("syn-cmt") || !pyOut.includes("&amp;")) {
  throw new Error("Python highlight test failed: " + pyOut);
}
const mdCode = inlineMd("Use `[not](https://example.com)` and *ital* and **bold** and [ok](https://example.com/a(b))");
if (!mdCode.includes("[not](https://example.com)</code>") || !mdCode.includes("<em>ital</em>") || !mdCode.includes("font-semibold") || !mdCode.includes('href="https://example.com/a(b)"')) {
  throw new Error("inlineMd test failed: " + mdCode);
}
console.log("HL_OK");
"""
            )
            hl_path = Path(td) / "hl_test.js"
            hl_path.write_text(hl_test, encoding="utf-8")
            hr = run_cmd([node, str(hl_path)])
            assert hr.returncode == 0 and b"HL_OK" in hr.stdout, (
                f"JS highlight test failed: {hr.stderr.decode('utf-8', errors='replace')}"
            )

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
    ap.add_argument("--issue", default=None, help="Explicit Linear issue ID override (e.g. SRES-42)")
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
        issue=args.issue,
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
