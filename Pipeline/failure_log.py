#!/usr/bin/env python3
"""
failure_log.py: why did a pipeline step fail? Used by run_pipeline.py.

Pure functions that read a step's output (reason, item errors, secrets) and one writer for
Pipeline/logs/steps_<run>/stepNN_<script>.ERROR.txt. Importing this opens no connection.
"""
import re
import signal
from datetime import datetime
from urllib.parse import quote

TRACE_START = "Traceback (most recent call last):"
TAIL_LINES = 50

# Lines a script prints when it catches an error and carries on. Kept narrow on purpose: a record
# title or a "| error | 0 |" table row must not count.
_ERROR_LINE = re.compile(
    r"\[(?:ERROR|CRITICAL)\]"
    r"|^\s*(?:❌\s*)?(?:Error (?:on|record|processing|fetching)\b|Error:|DBU? Error:)"
    r"|Batch error \[|\brequest (?:failed|error)\b|^\s*Failed to open\b")
# Wider net, only used to explain a step that did fail.
_LOOSE_ERROR = re.compile(r"\berror\b|exception|not found|no such|missing|refus|denied|failed", re.I)


def _lines(text):
    return text.replace("\r", "\n").splitlines()


def error_lines(text):
    """Lines that report an error the script itself handled."""
    return [l.strip() for l in _lines(text) if _ERROR_LINE.search(l)]


def signal_name(rc):
    try:
        return signal.Signals(-rc).name
    except ValueError:
        return f"signal {-rc}"


def last_traceback(text):
    """(traceback lines incl. the exception, lines after it), or ([], all lines)."""
    lines = _lines(text)
    starts = [i for i, l in enumerate(lines) if l.strip() == TRACE_START]
    if not starts:
        return [], lines
    i = starts[-1]
    end = next((j for j in range(i + 1, len(lines)) if lines[j].strip() and not lines[j][0].isspace()), len(lines) - 1)
    return lines[i:end + 1], lines[end + 1:]


def extract_reason(text, rc, timeout=None):
    """One line that says why the step failed. rc None means the runner stopped it (timeout)."""
    if rc is None:
        return f"stopped after {timeout}s: the step did not finish within its time limit"
    if rc < 0:
        name = signal_name(rc)
        hint = " (often out of memory: check `journalctl -k | grep -i oom`)" if name == "SIGKILL" else ""
        return f"killed by {name}{hint}"
    trace, after = last_traceback(text)
    if trace:
        later = [l.strip() for l in after if _ERROR_LINE.search(l)]
        if later:                       # the traceback was handled; this is what ended the step
            return later[-1]
        detail = next((l.strip() for l in after[:6] if l.startswith("DETAIL:")), "")
        return f"{trace[-1].strip()} {detail}".strip()
    lines = [l.strip() for l in after if l.strip()]
    found = error_lines(text) or [l for l in lines if _LOOSE_ERROR.search(l)]
    if found:
        return found[-1]
    return lines[-1] if lines else f"the script exited with code {rc} and printed no output"


def secret_masker(cfg, env):
    """Function that replaces the DB host and every password / API key by a placeholder."""
    pairs = [(cfg.get("host"), "<host>")]
    values = {cfg.get("password")} | {v for k, v in env.items() if re.search(r"PASSWORD|API_KEY|TOKEN|SECRET", k)}
    for v in values:
        if v and len(v) >= 6:           # shorter values would garble ordinary words
            pairs += [(v, "<secret>"), (quote(v, safe=""), "<secret>")]
    pairs = sorted({p for p in pairs if p[0]}, key=lambda p: -len(p[0]))

    def mask(text):
        for value, label in pairs:
            text = text.replace(value, label)
        return text
    return mask


def write_error_file(path, *, n, stage, name, status, secs, reason, command, resume, output, log_name):
    trace, _ = last_traceback(output)
    earlier = next((l for l in error_lines(output) if l not in reason), "")
    out = [f"STEP     {n}  {name}  ({stage})",
           f"RESULT   {status} after {secs:.1f}s, {datetime.now():%Y-%m-%d %H:%M:%S}",
           f"REASON   {reason}"]
    if earlier:
        out.append(f"EARLIER  {earlier}")
    out += [f"COMMAND  {command}", f"RESUME   {resume}", f"FULL LOG {log_name}"]
    if trace:
        out += ["", "TRACEBACK", *trace]
    tail = _lines(output)[-TAIL_LINES:]
    out += ["", f"LAST {len(tail)} LINES", *tail, ""]
    path.write_text("\n".join(out), encoding="utf-8")
