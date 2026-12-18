"""test ocr

:copyright: Copyright (c) 2017-2026 RadiaSoft LLC.  All Rights Reserved.
:license: http://www.apache.org/licenses/LICENSE-2.0.html
"""

import pytest


def test_openai(monkeypatch):
    from pykern import pkio, pkunit
    import pykern.pkcli
    from rnutil.pkcli import ocr

    calls = []

    def _call_openai(pdf_path, prompt, model):
        calls.append((pdf_path.basename, prompt, model))
        return {"output_text": "hello"}

    monkeypatch.setattr(ocr, "_call_openai", _call_openai)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    with pkunit.save_chdir_work():
        pkio.py_path("x.pdf").write_binary(b"%PDF-1.4\n")
        assert "x.txt" in str(ocr.openai("x.pdf"))
        assert pkio.read_text("x.txt") == "hello\n"
        assert calls == [
            (
                "x.pdf",
                ocr._DEFAULT_PROMPT,
                "test-model",
            ),
        ]
        with pytest.raises(pykern.pkcli.CommandError):
            ocr.openai("x.pdf")
        assert len(calls) == 1


def test_magick():
    from pykern import pkunit
    from rnutil.pkcli import ocr
    import subprocess

    import shutil

    if not shutil.which("magick"):
        pytest.skip("ImageMagick not available")
    r = subprocess.run(["fc-match", "--format=%{file}"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        pytest.skip("no font available via fc-match")
    f = r.stdout.strip()
    with pkunit.save_chdir_work():
        t = "Searchable text"
        subprocess.check_call(
            [
                "magick",
                "-size",
                "900x900",
                "xc:White",
                "-gravity",
                "Center",
                "-font",
                f,
                "-pointsize",
                "24",
                "-annotate",
                "0",
                # Need enough text to test
                t
                + " Lorem ipsum\ndolor sit amet, consectetur\nadipiscing elit, sed do\neiusmod tempor incididunt",
                "x.pdf",
            ],
        )

        out = subprocess.check_output(["gs", "-sDEVICE=txtwrite", "-o", "-", "x.pdf"])
        assert t.encode() not in out
        ocr.magick("x.pdf")
        out = subprocess.check_output(["gs", "-sDEVICE=txtwrite", "-o", "-", "x.pdf"])
        assert t.encode() in out


def test_ollama(monkeypatch):
    from base64 import b64decode
    from pykern import pkio, pkunit
    from pykern.pkcli import CommandError
    from pykern.pkcollections import PKDict
    from rnutil.pkcli import ocr
    from shutil import which
    from subprocess import check_call

    def _post(url, json, timeout):
        assert url == "http://127.0.0.1:11434/api/chat"
        assert json.model == "qwen3-vl:32b-instruct-q8_0"
        assert not json.stream
        p = b64decode(json.messages[0].images[0])
        assert p.startswith(b"\x89PNG")
        prompts.append(json.messages[0].content)
        a.append(p)
        t = next(i)
        return PKDict(ok=True, json=lambda: PKDict(message=PKDict(content=t)))

    if not which("gs"):
        pytest.skip("Ghostscript not available")
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.setattr(ocr.requests, "post", _post)
    a = []
    prompts = []
    i = iter(("Dear Pat\n\nWe went", "", "[CONTINUE]\nto town.\n\nLove, Jo"))
    with pkunit.save_chdir_work():
        check_call(
            [
                "gs",
                "-q",
                "-o",
                "x.pdf",
                "-sDEVICE=pdfwrite",
                "-c",
                "<< /PageSize [72 72] >> setpagedevice 0 0 10 10 rectfill showpage showpage 0 0 20 20 rectfill showpage",
            ]
        )
        ocr.ollama("x.pdf")
        assert len(set(a)) == 3
        assert "We went" not in prompts[0]
        for prompt in prompts[1:]:
            assert "We went" in prompt
            assert "Dear Pat" not in prompt
        assert pkio.read_text("x.txt") == "Dear Pat\n\nWe went to town.\n\nLove, Jo\n"
        pkio.py_path("x.pdf").copy(pkio.py_path("y.pdf"))
        i = iter(("Dear Pat", "We went  \n\nto town and", "came home.\n\nLove, Jo"))
        ocr.ollama("y.pdf")
        assert pkio.read_text("y.txt") == (
            "Dear Pat\n\nWe went to town and came home.\n\nLove, Jo\n"
        )
        with pytest.raises(CommandError):
            ocr.ollama("x.pdf")


def test_wrap_text():
    from rnutil.pkcli import ocr

    header = "4/3/81\n123 Main St\nDenver, CO\n\n"
    line = "word " * 15 + "today"
    url = "https://example.org/" + "long-path-" * 10
    ending = "\n\nLove,\nMom\n"
    assert ocr._wrap_text(f"{header}{line} next {url}{ending}") == (
        f"{header}{line}\nnext\n{url}{ending}"
    )


def test_wrap_text_ascii_punctuation():
    from rnutil.pkcli import ocr

    assert (
        ocr._wrap_text("\u201cIt\u2019s\u201d \u2013 a\u2014b\u2026\u00a0K\u00fche")
        == '"It\'s" -- a--b... K\u00fche\n'
    )
