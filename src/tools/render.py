"""Compile a LaTeX résumé to PDF bytes.

The résumé IS LaTeX (source of truth). Prefer **pdflatex** when it's installed —
résumés are written for it, so `times`, `\\pdfinfo`, and `\\textbf` all render
exactly as the original. Fall back to **Tectonic** (self-contained XeTeX) with a
sanitize pass: XeTeX lacks `\\pdfinfo` and the pdflatex-era `times` package
doesn't render bold, so we strip the former and swap the latter for `newtxtext`
(a Times clone that keeps bold/italic).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def _strip_pdfinfo(src: str) -> str:
    """Remove ``\\pdfinfo{...}`` (a pdfTeX-only primitive XeTeX chokes on)."""
    out = src
    while (i := out.find(r"\pdfinfo")) != -1:
        j = out.find("{", i)
        if j == -1:
            break
        depth, k = 1, j + 1
        while k < len(out) and depth:
            depth += (out[k] == "{") - (out[k] == "}")
            k += 1
        out = out[:i] + out[k:]
    return out


def _sanitize(src: str) -> str:
    """Make a pdflatex résumé compile with Tectonic's XeTeX engine AND keep bold:
    drop ``\\pdfinfo`` and swap the `times` package for `newtxtext` (Times clone
    with a real bold series — plain `times` renders \\textbf as regular in XeTeX)."""
    out = _strip_pdfinfo(src)
    out = "\n".join(
        re.sub(r"\btimes\b", "newtxtext", line) if "\\usepackage" in line else line
        for line in out.splitlines()
    )
    return out


# A cold Tectonic run downloads its bundle first, which is the slow case.
COMPILE_TIMEOUT_S = 180


def _run(cmd: list[str], tmp: str, name: str) -> bytes:
    # The source is model output built from a stranger's job posting. A runaway
    # macro used to hang the worker thread (or a dashboard request) for good.
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False,  # noqa: S603
                              timeout=COMPILE_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"LaTeX compile did not finish in {COMPILE_TIMEOUT_S}s") from exc
    out = Path(tmp) / f"{name}.pdf"
    if not out.exists():
        tail = (proc.stdout or proc.stderr).strip()[-500:]
        raise RuntimeError(f"LaTeX compile failed: {tail}")
    return out.read_bytes()


def sanitize_latex(tex: str) -> str:
    """Escape the LaTeX specials models keep writing bare in résumé BULLETS —
    `$500K`, `30% faster`, `AT&T`, `#1` — which break compilation (a naked `%`
    even silently comments out the rest of the line). Context-aware and
    body-only: the preamble's real `%` comments and tabular `&` separators are
    untouched, as is anything already escaped. Only used as a compile-failure
    retry, so a document that compiles is never rewritten."""
    import re

    # Literal "\n" written as TEXT (model artifact for a newline) — as a TeX
    # token `\n` is the undefined control word "n" whenever no letter follows,
    # so this match is never a real command (\newcommand etc. keep their
    # letters). Whole-document: the artifact lands inside preamble macros too.
    tex = re.sub(r"\\n(?![a-zA-Z])", "\n", tex)
    # Control characters (a stray \x02 inside "SDLC Practices") are not text in
    # any résumé, and XeTeX halts on them: "Text line contains an invalid character".
    tex = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", tex)
    # A line break with extra space, `\\[4pt]`, written with one backslash too
    # many: `\\\[4pt]` is a line break followed by `\[`, which opens display math
    # and fails at the next `\end{center}` ("invalid in math mode"). No résumé
    # has display math, so the extra backslash is never intended.
    tex = re.sub(r"(?<!\\)\\\\\\\[", r"\\\\[", tex)

    marker = "\\begin{document}"
    at = tex.find(marker)
    if at == -1:
        return tex
    head, body = tex[: at + len(marker)], tex[at + len(marker):]
    body = re.sub(r"(?<!\\)\$", r"\\$", body)          # $500K → \$500K
    body = re.sub(r"(?<=\d)\s?%", r"\\%", body)        # 30% → 30\% (digit-bound only)
    body = re.sub(r"(?<!\\)#(?=\d)", r"\\#", body)     # #1 → \#1
    # & is text (AT&T, "Applied AI & Agents") EXCEPT inside a tabular, where it
    # is the alignment tab. Which one it is depends on the ENVIRONMENT, so the
    # environment is tracked.
    #
    # This used to guess from the line ending — "a row ends with \\\\, body text
    # does not" — and the guess was wrong for the résumé it mattered most on.
    # The Skills block ends every line with \\\\ as an ordinary line break, so a
    # bare & in "Applied AI & Agents" was read as a tabular separator and left
    # alone. The repair pass ran, reported that it had changed the document, and
    # the compile failed on the identical error: no PDF, and the applier gated
    # with "no tailored résumé exists for this job".
    envs = r"tabular\*?|array|longtable|tabularx|matrix|align\*?|aligned|cases"
    begin_rx = re.compile(r"\\begin\{(?:" + envs + r")\}")
    end_rx = re.compile(r"\\end\{(?:" + envs + r")\}")
    depth, fixed_lines = 0, []
    for ln in body.splitlines():
        opens, closes = len(begin_rx.findall(ln)), len(end_rx.findall(ln))
        # A line that opens one counts as inside: its own & are separators.
        if depth <= 0 and opens == 0:
            ln = re.sub(r"(?<!\\)&", r"\\&", ln)
        depth = max(0, depth + opens - closes)
        fixed_lines.append(ln)
    return head + "\n".join(fixed_lines) + ("\n" if body.endswith("\n") else "")


_DOC_MARKER = "\\begin{document}"


def restore_preamble(seed_latex: str, tailored_latex: str) -> str:
    r"""Give the tailored résumé the SEED's preamble back, verbatim.

    Nothing above ``\begin{document}`` is the tailor's to write — packages,
    lengths and the ``\resumeSubheading`` macros are document machinery, not
    content — but it re-emits the whole file, so a copy slip lands there too and
    no other guard sees it. `validate()` anchors on ``\resumeSubheading{...}``
    call sites, never on the macro's definition; a mangled definition keeps the
    bullet count and, if it still parses, compiles clean.

    That is not hypothetical: one résumé had ``#2 \\\textit{\small#3}`` doubled
    into ``#2 \\\\textit{...}`` — legal LaTeX for two row breaks and the literal
    word "textit" — and every job title on the PDF read "textitSenior System /
    Software Engineer". It compiled, it passed, it was queued for an employer.

    Returns the tailored body under the seed's head. If either side lacks the
    marker we cannot tell head from body, so the tailored text is returned
    unchanged and the compile stays the backstop.
    """
    i, j = seed_latex.find(_DOC_MARKER), tailored_latex.find(_DOC_MARKER)
    if i == -1 or j == -1:
        return tailored_latex
    return seed_latex[: i + len(_DOC_MARKER)] + tailored_latex[j + len(_DOC_MARKER):]


def render_pdf(latex_source: str) -> bytes:
    """Compile LaTeX source to PDF bytes (pdflatex if available, else Tectonic)."""
    if (pdflatex := shutil.which("pdflatex")) is not None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "resume.tex").write_text(latex_source, encoding="utf-8")
            return _run([pdflatex, "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error",
                         "-output-directory", tmp, str(Path(tmp) / "resume.tex")], tmp, "resume")
    if (tectonic := shutil.which("tectonic")) is not None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "resume.tex"
            src.write_text(_sanitize(latex_source), encoding="utf-8")
            return _run([tectonic, "--outdir", tmp, "--chatter", "minimal", str(src)],
                        tmp, "resume")
    raise RuntimeError("no LaTeX engine on PATH — install pdflatex (TeX Live) or tectonic")
