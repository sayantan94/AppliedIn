"""Turn the résumé a person actually has (a PDF) into the LaTeX the pipeline needs.

Nobody new to this has their résumé as LaTeX, and asking for it was the step
that stopped people at the door. The model TRANSCRIBES the PDF into the layout
below; it is told to change no fact and add none. That instruction is not the
safeguard. The safeguards are in code and in front of the person:

  * the result must have the sections and macros the truthfulness guard reads,
    and must compile, or it is refused;
  * nothing is saved here. The caller shows the rendered page next to a warning
    to check it against the original, and only the person's confirmation saves.
"""

from __future__ import annotations

import base64
import re

MAX_PDF_BYTES = 5_000_000

# The layout every imported résumé is written into. The macro names are the
# ones the tailor's truthfulness check reads; see AGENTS.md.
TEMPLATE = r"""\documentclass[letterpaper,10pt]{article}

\usepackage[empty]{fullpage}
\usepackage{titlesec}
\usepackage{geometry}
\usepackage{enumitem}
\usepackage[hidelinks]{hyperref}
\usepackage{xcolor}
\pagestyle{empty}

\geometry{letterpaper, left=0.5in, right=0.5in, top=0.4in, bottom=0.4in}
\setlength{\parindent}{0pt}
\raggedbottom

\titleformat{\section}{
  \vspace{-4pt}\scshape\raggedright\large\bfseries
}{}{0em}{}[\color{black}\titlerule \vspace{-4pt}]

% \resumeSubheading{top left}{top right}{bottom left}{bottom right}
\newcommand{\resumeSubheading}[4]{%
  \vspace{3pt}%
  \textbf{#1} \hfill \textbf{#2} \\
  \textit{#3} \hfill \textit{#4}\par\vspace{1pt}}
% \resumeSubheadingSingle{name}{technologies}{date}
\newcommand{\resumeSubheadingSingle}[3]{%
  \vspace{3pt}%
  \textbf{#1} \textit{(#2)} \hfill \textbf{#3}\par\vspace{1pt}}
\newcommand{\resumeItem}[1]{\item #1}
\newcommand{\resumeItemListStart}{%
  \begin{itemize}[leftmargin=1.2em, itemsep=0pt, topsep=1pt, parsep=0pt]}
\newcommand{\resumeItemListEnd}{\end{itemize}}

\begin{document}

\begin{center}
    {\Huge \bfseries FULL NAME} \\[4pt]
    City, ST \hspace{2pt}|\hspace{2pt} email \hspace{2pt}|\hspace{2pt}
    phone \hspace{2pt}|\hspace{2pt}
    \href{https://www.linkedin.com/in/handle}{LinkedIn}
\end{center}

\vspace{-8pt}

\section{Experience}
\resumeSubheading{Job Title}{Start -- End}{Employer}{City, ST}
\resumeItemListStart
    \resumeItem{One bullet, exactly as the résumé says it.}
\resumeItemListEnd

\section{Skills}
\textbf{Category:} item, item, item

\section{Projects}
\resumeSubheadingSingle{Project Name}{technologies}{date}
\resumeItemListStart
    \resumeItem{One bullet.}
\resumeItemListEnd

\section{Education}
\resumeSubheading{School}{Graduated Month Year}{Degree}{City, ST}

\end{document}
"""

_PROMPT = """You are transcribing a résumé from the attached PDF into LaTeX.

Write the SAME résumé in the layout below. This is a transcription, not a rewrite:
- Copy every employer, title, date, place, degree, number and bullet exactly. Do not
  reword, shorten, merge, reorder, improve or drop anything.
- Add nothing that is not in the PDF. If the PDF has no Summary or Projects section,
  leave that section out. If it has a section the layout lacks (Summary,
  Certifications, Publications), add it as a \\section in the same style, in the
  PDF's order.
- Keep the preamble and the macro definitions exactly as given.
- Every job and every school is one \\resumeSubheading{..}{..}{..}{..} call on ONE
  line. Every project is one \\resumeSubheadingSingle{..}{..}{..} call on ONE line;
  leave an argument empty ({}) when the PDF does not give it.
- Every bullet is one \\resumeItem{...} inside \\resumeItemListStart /
  \\resumeItemListEnd.
- Escape LaTeX specials in the text: & % $ # _ become \\& \\% \\$ \\# \\_.
- The sections named Experience, Skills and Education must exist under exactly
  those names when the PDF has them under any heading (for example "Work History"
  becomes Experience, "Technical Skills" becomes Skills).

Answer with the complete .tex file and nothing else.

LAYOUT:
"""


class ImportError_(ValueError):
    """Why a PDF could not become a résumé, in words for the person."""


def _strip_fence(text: str) -> str:
    text = (text or "").strip()
    fenced = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", text, re.S)
    return (fenced.group(1) if fenced else text).strip() + "\n"


def _transcribe(pdf: bytes) -> str:
    """The one call that reaches a model. Tests replace it."""
    import litellm

    from core.config import get_settings

    data = base64.b64encode(pdf).decode()
    reply = litellm.completion(
        model=get_settings().agent_model("import"),
        messages=[{"role": "user", "content": [
            {"type": "text", "text": _PROMPT + TEMPLATE},
            {"type": "file", "file": {"filename": "resume.pdf",
                                      "file_data": f"data:application/pdf;base64,{data}"}},
        ]}])
    return reply.choices[0].message.content or ""


def check_shape(tex: str) -> None:
    """The parts the pipeline reads by name. Without them the tailor's guard has
    nothing to compare against, so a résumé missing them is refused here."""
    missing = [name for name in ("Experience", "Education")
               if f"\\section{{{name}}}" not in tex]
    if missing:
        raise ImportError_(
            "The converted résumé has no " + " or ".join(missing) + " section, so "
            "it could not be read reliably. Try a text-based PDF (not a scan), or "
            "upload the LaTeX source.")
    if "\\resumeSubheading{" not in tex or "\\resumeItem{" not in tex:
        raise ImportError_("The converted résumé came back in the wrong layout. "
                           "Try again, or upload the LaTeX source.")


def from_pdf(pdf: bytes) -> str:
    """LaTeX for this PDF, shaped for the pipeline. Not compiled and not saved:
    the caller does both, after the person has looked at it."""
    if not pdf.startswith(b"%PDF"):
        raise ImportError_("That file is not a PDF.")
    if len(pdf) > MAX_PDF_BYTES:
        raise ImportError_("That PDF is too large to be a résumé (5 MB at most).")
    try:
        tex = _strip_fence(_transcribe(pdf))
    except Exception as exc:  # noqa: BLE001
        raise ImportError_(f"The résumé could not be read: {str(exc)[-200:]}") from exc
    check_shape(tex)
    return tex
