"""Assemble the self-contained console from its HTML, CSS, and JS sources."""

import argparse
import json
from pathlib import Path
import subprocess


UI_DIR = Path(__file__).resolve().parent
SRC_DIR = UI_DIR / "src"
CSS_FILES = (
    "styles/tokens.css",
    "styles/layout.css",
)
JS_FILES = (
    "js/transport.js",
    "js/live_bar.js",
    "js/slots_view.js",
    "js/strategy_view.js",
    "js/ledger_monitor.js",
    "js/task_drawer.js",
    "js/orbit_view.js",
    "js/plugin_view.js",
    "js/particles_fx.js",
    "js/main.js",
)
CSS_MARKER = "/* {{INLINE_CSS}} */"
JS_MARKER = "/* {{INLINE_JS}} */"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", dest="check", action="store_true",
                        help="run node --check on the inline script (default)")
    checks.add_argument("--no-check", dest="check", action="store_false",
                        help="skip the JavaScript syntax check")
    parser.set_defaults(check=True)
    args = parser.parse_args()

    try:
        plugin_version = json.loads((UI_DIR.parent / "plugin.json").read_text(encoding="utf-8-sig"))["version"]
        if not isinstance(plugin_version, str) or not plugin_version.strip():
            parser.exit(1, "Build failed: plugin.json version must be a non-empty string.\n")
        shell = (SRC_DIR / "templates/shell.html").read_text(encoding="utf-8-sig")
        if shell.count(CSS_MARKER) != 1 or shell.count(JS_MARKER) != 1:
            parser.exit(1, "Build failed: shell.html must contain each inline marker once.\n")

        css = "\n".join((SRC_DIR / name).read_text(encoding="utf-8-sig") for name in CSS_FILES)
        js = "\n".join((SRC_DIR / name).read_text(encoding="utf-8-sig") for name in JS_FILES)
        before_css, css_sep, after_css = shell.partition(CSS_MARKER)
        between, js_sep, after_js = after_css.partition(JS_MARKER)
        if not css_sep or not js_sep:
            parser.exit(1, "Build failed: CSS marker must appear before JS marker in shell.html.\n")
        html = f"{before_css}{css}{between}{js}{after_js}"
        html = html.replace("{{PLUGIN_VERSION}}", plugin_version)

        check_result = "JavaScript syntax check skipped (--no-check)."
        if args.check:
            _, opening_tag, remainder = html.partition("<script>")
            script, closing_tag, _ = remainder.partition("</script>")
            if not opening_tag or not closing_tag:
                parser.exit(1, "Build failed: assembled HTML is missing its inline script.\n")
            try:
                subprocess.run(["node", "--check"], input=script.encode("utf-8"), check=True)
            except FileNotFoundError:
                parser.exit(1, "JavaScript syntax check failed: node is not on PATH.\n")
            except subprocess.CalledProcessError as exc:
                parser.exit(1, f"JavaScript syntax check failed (node exit code {exc.returncode}).\n")
            check_result = "JavaScript syntax check passed (node --check)."

        output = html.encode("utf-8")
        (UI_DIR / "console.html").write_bytes(output)
    except (OSError, UnicodeError) as exc:
        parser.exit(1, f"Build failed: {exc}\n")

    print(f"Built ui/console.html ({len(output):,} bytes).")
    print(check_result)


if __name__ == "__main__":
    main()
