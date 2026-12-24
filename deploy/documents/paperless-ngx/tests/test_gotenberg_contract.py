"""Check Paperless's Gotenberg request format with the shipped HTTP client."""

import ast
import json
import os
import sys
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

import httpx
from gotenberg_client import GotenbergClient
from gotenberg_client.options import PdfAFormat

from paperless_usl_gotenberg import PdfARemediationError
from paperless_usl_gotenberg import merge_email_pdfs
from paperless_usl_gotenberg import pdfa_format

RENDERER = "http://renderer.example.test"


class GotenbergContract(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.residual = "0"
        transport = patch.object(httpx.Client, "send", side_effect=self.capture)
        transport.start()
        self.addCleanup(transport.stop)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.office = root / "document.rtf"
        self.office.write_text(r"{\rtf1 Synthetic Office fixture}")
        self.html = root / "index.html"
        self.html.write_text("<p>Synthetic message fixture</p>")
        self.pages = [root / "z-text.pdf", root / "a-html.pdf"]
        for path in self.pages:
            path.write_bytes(b"%PDF-1.7\n")

    def capture(self, request, **kwargs):
        headers = f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode()
        parts = BytesParser(policy=policy.default).parsebytes(headers + request.read())
        fields = {}
        order = []
        for part in parts.iter_parts():
            name = part.get_param("name", header="Content-Disposition")
            filename = part.get_filename()
            if filename:
                order.append(filename)
            else:
                fields[name] = part.get_content()
        self.requests.append((request.url.path, fields, order))
        headers = {"Content-Type": "application/pdf", "Content-Disposition": "attachment; filename=preview.pdf"}
        if "remediate" in fields.get("stages", "") and self.residual is not None:
            headers["Gotenberg-Remediation-Residual"] = self.residual
        return httpx.Response(
            200,
            headers=headers,
            content=b"%PDF-1.7\n",
            request=request,
        )

    def render_office(self):
        with GotenbergClient(RENDERER) as client, client.libre_office.to_pdf() as route:
            route.update_indexes(update_indexes=False)
            route.pdf_format(pdfa_format(PdfAFormat.A2b, office=True)).convert(self.office).run()

    def test_existing_managed_renderer_uses_legacy_forms(self):
        with patch.dict(os.environ, {}, clear=True):
            self.render_office()
            merge_email_pdfs(RENDERER, 5, self.pages, PdfAFormat.A2b)
        office, merge = self.requests
        self.assertEqual(office, (
            "/forms/libreoffice/convert", {"updateIndexes": "false", "pdfa": "PDF/A-2b"}, ["document.rtf"],
        ))
        self.assertEqual(merge[:2], ("/forms/pdfengines/merge", {"pdfa": "PDF/A-2b"}))
        self.assert_merge_order(merge[2])

    def assert_merge_order(self, files):
        self.assertEqual(files, sorted(files))
        self.assertEqual([filename.partition("_")[2] for filename in files], ["z-text.pdf", "a-html.pdf"])

    def test_version_9_uses_native_office_and_ordered_email_stages(self):
        with patch.dict(os.environ, {"USL_PAPERLESS_GOTENBERG_IMAGE": "gotenberg/gotenberg:9.8"}, clear=True):
            self.render_office()
            with GotenbergClient(RENDERER) as client, client.chromium.html_to_pdf() as route:
                route.pdf_format(pdfa_format(PdfAFormat.A3b)).index(self.html).run()
            merge_email_pdfs(RENDERER, 5, self.pages, PdfAFormat.A3b)
        office, chromium, merge = self.requests
        remediation = {"op": "remediate", "profile": "PDF/A-3b"}
        self.assertEqual(office, (
            "/forms/libreoffice/convert", {"updateIndexes": "false", "nativePdfa": "PDF/A-2b"}, ["document.rtf"],
        ))
        self.assertEqual(chromium[0], "/forms/chromium/convert/html")
        self.assertEqual(json.loads(chromium[1]["stages"]), [remediation])
        self.assertNotIn("pdfa", chromium[1])
        self.assertEqual(merge[0], "/forms/pdf/pipe")
        self.assert_merge_order(merge[2])
        self.assertEqual(set(merge[1]), {"stages"})
        self.assertEqual(json.loads(merge[1]["stages"]), [{"op": "merge"}, remediation])

    def test_version_9_refuses_an_email_pdf_that_remediation_left_nonconforming(self):
        # Gotenberg answers 200 and counts the violations that remain.
        with patch.dict(os.environ, {"USL_PAPERLESS_GOTENBERG_API_MAJOR": "9"}, clear=True):
            for residual in ("3", "", None):
                self.residual = residual
                with self.subTest(residual=residual), self.assertRaises(PdfARemediationError):
                    merge_email_pdfs(RENDERER, 5, self.pages, PdfAFormat.A3b)
            self.residual = "0"
            self.assertEqual(merge_email_pdfs(RENDERER, 5, self.pages, PdfAFormat.A3b), b"%PDF-1.7\n")

    def test_version_9_checks_a_text_only_email_merged_as_one_file(self):
        with patch.dict(os.environ, {"USL_PAPERLESS_GOTENBERG_API_MAJOR": "9"}, clear=True):
            self.residual = "2"
            with self.assertRaises(PdfARemediationError):
                merge_email_pdfs(RENDERER, 5, [self.pages[0]], PdfAFormat.A2b)
            self.residual = "0"
            merge_email_pdfs(RENDERER, 5, [self.pages[0]], PdfAFormat.A2b)
        path, form, files = self.requests[-1]
        self.assertEqual(path, "/forms/pdf/pipe")
        self.assertEqual(json.loads(form["stages"]), [{"op": "merge"}, {"op": "remediate", "profile": "PDF/A-2b"}])
        self.assertEqual(files, ["00000_z-text.pdf"])

    def test_the_patched_mail_parser_archives_every_email_through_the_checked_merge(self):
        # The image build runs this file after apply_overlay.py, with the
        # patched Paperless source on the path.
        source = next(
            (Path(entry) / "paperless/parsers/mail.py" for entry in sys.path
             if (Path(entry or ".") / "paperless/parsers/mail.py").is_file()),
            None,
        )
        if source is None:
            self.skipTest("The patched Paperless source is not on the path.")
        tree = ast.parse(source.read_text(encoding="utf-8"))
        generate = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "generate_pdf"
        )
        calls = [node for node in ast.walk(generate) if isinstance(node, ast.Call)]
        merges = [call for call in calls if getattr(call.func, "id", None) == "merge_email_pdfs"]
        self.assertEqual(len(merges), 2, "text-only and HTML emails both use the checked merge")
        for call in calls:
            for keyword in call.keywords:
                if keyword.arg == "convert_to_pdfa":
                    self.assertIs(ast.literal_eval(keyword.value), False)
        # Upstream copied the unchecked PDF with read_bytes() up to 3.5 and
        # with shutil.copyfile() since 3.6.
        self.assertNotIn("mail_pdf_file.read_bytes()", ast.unparse(generate))
        self.assertNotIn("copyfile(mail_pdf_file", ast.unparse(generate))

    def test_managed_version_9_without_archive_profile_only_merges(self):
        with patch.dict(os.environ, {"USL_PAPERLESS_GOTENBERG_API_MAJOR": "9"}, clear=True):
            merge_email_pdfs(RENDERER, 5, [self.pages[1]], None)
        self.assertEqual(len(self.requests), 1)
        path, form, files = self.requests[0]
        self.assertEqual(path, "/forms/pdf/pipe")
        self.assertEqual(json.loads(form["stages"]), [{"op": "merge"}])
        self.assertEqual(files, ["00000_a-html.pdf"])


if __name__ == "__main__":
    unittest.main()
