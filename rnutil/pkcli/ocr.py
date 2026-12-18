"""ocr utility

:copyright: Copyright (c) 2017-2026 RadiaSoft LLC.  All Rights Reserved.
:license: http://www.apache.org/licenses/LICENSE-2.0.html
"""

from pykern.pkcollections import PKDict
import base64
import os
import pykern.pkcli
import pykern.pkio
import pykern.pkjson
import re
import requests
import subprocess
import tempfile
import textwrap


_OLLAMA_MODEL = "qwen3-vl:32b-instruct-q8_0"
_OPENAI_MODEL = "gpt-5-mini"
_PUNCTUATION = str.maketrans(
    {
        "\u00a0": " ",
        "\u2013": "--",
        "\u2014": "--",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
    }
)
_DEFAULT_PROMPT = textwrap.dedent(
    """
    Transcribe this PDF into clean, readable plain text.

    Focus on the sender's written message. For handwritten letters, greeting
    cards, notes, or postcards, include the date, salutation, body,
    postscripts, addresses, phone numbers, and signoff. Omit decorative
    artwork, printed greeting-card slogans, copyright notices, product codes,
    blank pages, and bleed-through from the reverse side unless they are part
    of the sender's message.

    Preserve the author's wording, spelling, punctuation, ampersands, dashes,
    names, numbers, and dates as closely as readability allows. Do not
    summarize, modernize, explain, or translate. If text is unclear, use
    [illegible] rather than guessing.

    Use only 7-bit ASCII for punctuation: straight quotes, "--" for dashes,
    and "..." for ellipses. Keep letters such as umlauts and accents as written.

    Formatting matters:
    - Use a blank line between logical paragraphs.
    - Return each prose paragraph on one line. The application wraps it.
    - Preserve original line breaks for addresses, phone-number blocks,
      postscripts, signoffs, lists, calculations, and intentionally short
      handwritten lines.

    Return only the transcription.
    """,
).strip()


def magick(file_pdf):
    """Run tesseract on file_pdf

    See http://kiirani.com/2013/03/22/tesseract-pdf.html

    Args:
        file_pdf (str): file to convert
    """
    from random import randint

    assert os.path.isfile(file_pdf), "{}: not found".format(file_pdf)
    p = "ocr-{}".format(randint(100000, 999999))
    t = "{}.tif".format(p)
    n = "{}.pdf".format(p)
    z = "zz-{}".format(file_pdf)
    for f in t, n, z:
        assert not os.path.exists(f), "{}: must not exist"
    subprocess.check_call(["magick", "-density", "300", file_pdf, "-depth", "8", t])
    subprocess.check_call(["tesseract", t, p, "pdf"])
    os.remove(t)
    os.rename(file_pdf, z)
    os.rename(n, file_pdf)
    os.remove(z)


def ollama(file_pdf):
    """Transcribe a handwritten PDF to .txt with local Ollama (OLLAMA_MODEL)."""

    continuation = "[CONTINUE]"

    def _page(p, previous):
        prompt = _DEFAULT_PROMPT.replace("this PDF", "this page")
        prompt += (
            "\nFollow the writer's reading order across columns and card panels."
            " Join prose that continues across panels with a space, without a"
            " paragraph break. Leave unfinished sentences unfinished."
        )
        if previous:
            prompt += (
                "\nThe previous page ended with this paragraph (context only,"
                " do not repeat it):\n"
                f"{previous}\n"
                "If the first text on this page continues that paragraph,"
                f" start your transcription with {continuation} followed by"
                " the text on this page. Otherwise return only this page's text."
            )
        r = requests.post(
            "http://127.0.0.1:11434/api/chat",
            json=PKDict(
                messages=[
                    PKDict(
                        content=prompt,
                        images=[
                            base64.b64encode(pykern.pkio.read_binary(p)).decode("ascii")
                        ],
                        role="user",
                    )
                ],
                model=os.environ.get("OLLAMA_MODEL") or _OLLAMA_MODEL,
                options=PKDict(num_ctx=8192, temperature=0),
                stream=False,
            ),
            timeout=600,
        )
        if not r.ok:
            pykern.pkcli.command_error("Ollama API error {}: {}", r.status_code, r.text)
        t = r.json()
        if t.get("done_reason") == "length":
            pykern.pkcli.command_error(
                "Ollama truncated transcription of {}", p.basename
            )
        return t["message"]["content"].strip()

    def _pages(d):
        subprocess.check_call(
            [
                "gs",
                "-q",
                "-dSAFER",
                "-o",
                f"{d}/%08d.png",
                "-sDEVICE=png16m",
                "-r200",
                str(f.pdf),
            ]
        )
        paragraphs = []
        for p in pykern.pkio.sorted_glob(f"{d}/*.png"):
            t = _page(p, paragraphs[-1] if paragraphs else "")
            continues = t.startswith(continuation)
            if not (t := t.removeprefix(continuation).strip()):
                continue
            if continues and paragraphs:
                t = paragraphs.pop().rstrip() + " " + t
            paragraphs.extend(t.split("\n\n"))
        # Models sometimes omit the marker at a page or panel boundary.
        return re.sub(
            r"(?<=[a-z])[ \t]*\n\s*\n(?=[a-z])",
            " ",
            "\n\n".join(paragraphs),
        )

    f = _paths(file_pdf)
    with tempfile.TemporaryDirectory() as d:
        return pykern.pkio.write_text(f.txt, _wrap_text(_pages(d)))


def openai(file_pdf):
    """Send file_pdf to OpenAI vision and write same-basename .txt.

    Args:
       file_pdf (str): PDF path
    """

    f = _paths(file_pdf)
    return pykern.pkio.write_text(
        f.txt,
        _extract_output_text(
            _call_openai(
                f.pdf,
                _DEFAULT_PROMPT,
                os.environ.get("OPENAI_MODEL") or _OPENAI_MODEL,
            )
        ),
    )


def _call_openai(pdf_path, prompt, model):
    def _prompt():
        return {
            "model": model,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_file",
                            "filename": pdf_path.basename,
                            "file_data": "data:application/pdf;base64,{}".format(
                                base64.b64encode(
                                    pykern.pkio.read_binary(pdf_path)
                                ).decode("ascii"),
                            ),
                        },
                        {
                            "type": "input_text",
                            "text": prompt,
                        },
                    ],
                },
            ],
        }

    def _response_text(response):
        try:
            return pykern.pkjson.dump_pretty(response.json()).rstrip()
        except ValueError:
            return response.text

    if not (k := os.environ.get("OPENAI_API_KEY")):
        pykern.pkcli.command_error("OPENAI_API_KEY is not set")
    r = requests.post(
        "{}/responses".format(
            os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip(
                "/",
            ),
        ),
        headers={
            "Authorization": f"Bearer {k}",
            "Content-Type": pykern.pkjson.CONTENT_TYPE,
        },
        json=_prompt(),
        timeout=300,
    )
    if not r.ok:
        pykern.pkcli.command_error(
            "OpenAI API error {}: {}",
            r.status_code,
            _response_text(r),
        )
    try:
        return r.json()
    except ValueError:
        pykern.pkcli.command_error("OpenAI API returned non-JSON response: {}", r.text)


def _extract_output_text(response):
    if isinstance(response.get("output_text"), str):
        return _wrap_text(response["output_text"])
    rv = []
    for o in response.get("output", []):
        if o.get("type") == "message":
            for c in o.get("content", []):
                if c.get("type") in ("output_text", "text"):
                    rv.append(c.get("text", ""))
        elif o.get("type") == "output_text":
            rv.append(o.get("text", ""))
    if rv:
        return _wrap_text("".join(rv))
    pykern.pkcli.command_error(
        "OpenAI response did not contain output text: {}",
        pykern.pkjson.dump_pretty(response).rstrip(),
    )


def _paths(file_pdf):
    def _pdf_path(file_pdf):
        p = pykern.pkio.py_path(file_pdf)
        if not p.check(file=1):
            pykern.pkcli.command_error("{}: not found", p)
        if p.ext.lower() != ".pdf":
            pykern.pkcli.command_error("{}: not a PDF", p)
        return p

    p = _pdf_path(file_pdf)
    o = p.new(ext="txt")
    if o.exists():
        pykern.pkcli.command_error("refusing to overwrite existing file={}", o)
    return PKDict(pdf=p, txt=o)


def _wrap_text(text):
    """Wrap long lines without merging intentional breaks or splitting words."""
    text = text.translate(_PUNCTUATION)
    wrapper = textwrap.TextWrapper(
        width=80, break_long_words=False, break_on_hyphens=False
    )
    return (
        "\n".join(
            wrapper.fill(line) if len(line) > wrapper.width else line
            for line in text.splitlines()
        )
        + "\n"
    )
