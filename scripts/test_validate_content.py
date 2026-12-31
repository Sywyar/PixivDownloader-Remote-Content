from pathlib import Path
import copy
from datetime import timedelta
import unittest
from urllib.parse import urlsplit

import validate_content as validator


DOCUMENT = (Path(__file__).parents[1]
            / "announcements" / "welcome-2026-08-12" / "en-US.html").read_text(encoding="utf-8")
TITLE = "Welcome to PixivDownloader"
SVG = (
    '<svg class="art" viewBox="0 0 10 10" aria-hidden="true"><g class="sway" transform="rotate(4 5 5)">'
    '<path fill="#b01018" d="M0 0h10v10h-10z"/><circle cx="5" cy="5" r="2" fill="none" stroke="#f0b440"/>'
    '</g></svg>'
)


def validate(source: str) -> None:
    parser = validator.AnnouncementParser(validator.ROOT / "fixture.html", "en-US", TITLE)
    parser.feed(source)
    parser.close_and_validate()


class ContentValidatorTest(unittest.TestCase):
    def current_index(self):
        return validator.load_index_bytes(validator.INDEX_PATH.read_bytes(), "index.json")

    def test_current_document_is_accepted(self):
        validate(DOCUMENT)
        validator.validate_index(self.current_index())
        signature = validator.load_index_bytes(
            validator.SIGNATURE_PATH.read_bytes(), "index.json.sig")
        validator.validate_signature(signature)

    def test_active_or_external_content_is_rejected(self):
        attacks = (
            DOCUMENT.replace("</body>", "<script>alert(1)</script></body>"),
            DOCUMENT.replace("<main>", '<main onclick="alert(1)">'),
            DOCUMENT.replace("</body>", "<iframe srcdoc=x></iframe></body>"),
            DOCUMENT.replace("body {", "body { background-image: url(https://evil.example/x);"),
            DOCUMENT.replace("body {", "body { background-image: linear-gradient(red, blue);"),
            DOCUMENT.replace("https://github.com/Sywyar/PixivDownloader",
                             "https://evil.example/PixivDownloader", 1),
            DOCUMENT.replace("<body>", "<?xml version='1.0'?><body>"),
        )
        for source in attacks:
            with self.subTest(source=source[-100:]):
                with self.assertRaises(validator.ValidationError):
                    validate(source)

    def test_inline_svg_shapes_are_accepted(self):
        validate(DOCUMENT.replace("</header>", SVG + "</header>", 1))

    def test_unsafe_svg_is_rejected(self):
        replacements = (
            ("<path ", "<script>alert(1)</script><path "),
            ("<path ", "<style>path{fill:red}</style><path "),
            ("<path ", "<foreignObject></foreignObject><path "),
            ("<path ", '<image href="https://evil.example/x.png"/><path '),
            ("<path ", '<use href="#shape"/><path '),
            ("<path ", '<a href="https://evil.example/"></a><path '),
            ("<path ", '<animate attributeName="d"/><path '),
            ("<path ", "<text>label</text><path "),
            ("<path ", "label<path "),
            ("<path ", '<path onload="alert(1)" '),
            ("<path ", '<path style="fill:red" '),
            ("<path ", '<path href="https://evil.example/x" '),
            ('fill="#b01018"', 'fill="url(https://evil.example/x)"'),
            ('fill="#b01018"', 'fill="URL(#shape)"'),
            ('fill="#b01018"', 'fill="&#117;rl(#shape)"'),
            ('class="sway"', 'class="sway other"'),
            (' aria-hidden="true"', ""),
            (' viewBox="0 0 10 10"', ""),
        )
        for old, new in replacements:
            with self.subTest(new=new):
                self.assertIn(old, SVG)
                with self.assertRaises(validator.ValidationError):
                    validate(DOCUMENT.replace("</header>", SVG.replace(old, new, 1) + "</header>", 1))
        with self.assertRaises(validator.ValidationError):
            validate(DOCUMENT.replace("<main>", SVG + "<main>", 1))

    def test_security_policy_is_required_verbatim(self):
        with self.assertRaises(validator.ValidationError):
            validate(DOCUMENT.replace("script-src 'none'; ", "", 1))

    def test_report_links_require_exact_approved_urls(self):
        reports = (
            "https://bugzilla.mozilla.org/show_bug.cgi?id=2083449",
            "https://emudhra.we-have-a-problem.com/",
            "https://www.cve.org/CVERecord?id=CVE-2026-111943",
            "https://go.dev/issue/82345",
            "https://ops.java/emudhra",
        )
        for url in reports:
            host = urlsplit(url).netloc
            with self.subTest(url=url):
                validate(DOCUMENT.replace("https://github.com/Sywyar/PixivDownloader", url, 1))
            variants = (
                url.replace("https:", "http:", 1),
                url.replace("https://", "https://user@", 1),
                url.replace("https://", "https://evil.example/", 1),
                url.replace(host, host + ":443", 1),
                url.replace(host, host + ".evil.example", 1),
                url + "/other",
                url + "?redirect=https://evil.example/",
                url + "#other",
                url + "%2f",
            )
            for variant in variants:
                with self.subTest(variant=variant):
                    with self.assertRaises(validator.ValidationError):
                        validate(DOCUMENT.replace(
                            "https://github.com/Sywyar/PixivDownloader", variant, 1))

    def test_only_indexed_html_is_allowed(self):
        original_listing = validator.listed_repository_files
        validator.listed_repository_files = lambda: original_listing() | {Path("outside.html")}
        try:
            with self.assertRaises(validator.ValidationError):
                validator.validate_index(
                    validator.load_index_bytes(validator.INDEX_PATH.read_bytes(), "index.json"))
        finally:
            validator.listed_repository_files = original_listing

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(validator.ValidationError):
            validator.load_index_bytes(b'{"schemaVersion":1,"schemaVersion":1}', "fixture")

    def test_index_sequence_validity_and_document_digest_are_required(self):
        mutations = []
        generated = validator.utc_timestamp(self.current_index()["generatedAt"], "generatedAt")
        too_late = (generated + validator.MAX_INDEX_VALIDITY + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        for key, value in (("sequence", 0),
                           ("expiresAt", too_late)):
            candidate = copy.deepcopy(self.current_index())
            candidate[key] = value
            mutations.append(candidate)
        candidate = copy.deepcopy(self.current_index())
        candidate["announcements"][0]["locales"]["en-US"]["contentSha256"] = "0" * 64
        mutations.append(candidate)
        for candidate in mutations:
            with self.subTest(candidate=candidate):
                with self.assertRaises(validator.ValidationError):
                    validator.validate_index(candidate)

    def test_signature_metadata_is_strict(self):
        signature = validator.load_index_bytes(
            validator.SIGNATURE_PATH.read_bytes(), "index.json.sig")
        for key, value in (("algorithm", "RSA"), ("keyId", "unknown"), ("value", "AA==")):
            candidate = dict(signature)
            candidate[key] = value
            with self.subTest(key=key):
                with self.assertRaises(validator.ValidationError):
                    validator.validate_signature(candidate)

    def test_published_documents_and_metadata_are_immutable(self):
        current = validator.validate_index(
            self.current_index())
        original_show = validator.git_show
        original_read_bytes = Path.read_bytes

        def baseline(_ref, path):
            return original_read_bytes(validator.ROOT / path)

        validator.git_show = baseline
        try:
            validator.protect_published_content("base", current)

            def tampered(_ref, path):
                content = baseline(_ref, path)
                if path.endswith("/en-US.html"):
                    return content + b"tampered"
                return content

            validator.git_show = tampered
            with self.assertRaises(validator.ValidationError):
                validator.protect_published_content("base", current)
        finally:
            validator.git_show = original_show


if __name__ == "__main__":
    unittest.main()
