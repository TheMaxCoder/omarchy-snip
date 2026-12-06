from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
SNIP = REPO / "bin/snip"
DEFAULTS = json.loads((REPO / "config.example.json").read_text(encoding="utf-8"))
PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg==")
OTHER_PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAsTj2FAAAAABJRU5ErkJggg==")
GIF = b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


class BackendTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.history = self.root / "history.json"
        self.config = self.root / "config.json"
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = {
            **os.environ,
            "HOME": str(self.root),
            "PATH": str(self.bin),
            "SNIP_DATA_DIR": str(self.root / "data"),
            "SNIP_CLIPBOARD_FILE": str(self.history),
            "SNIP_CONFIG_FILE": str(self.config),
            "SNIP_HYPR_DIR": str(self.root / "hypr"),
            "XDG_CONFIG_HOME": str(self.root / "xdg-config"),
            "XDG_STATE_HOME": str(self.root / "xdg-state"),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "OMARCHY_PATH": "",
            "VISUAL": "",
            "EDITOR": "",
        }
        self.write_history("clipboard value")

    def run_snip(self, *args, stdin=None):
        return subprocess.run(
            [SNIP, *map(str, args)], cwd=self.root, env=self.env, capture_output=True,
            encoding="utf-8", input=stdin, timeout=10,
        )

    def snip(self, *args, success=True, stdin=None):
        result = self.run_snip(*args, stdin=stdin)
        if not success:
            self.assertNotEqual(result.returncode, 0)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def write_history(self, *texts):
        self.history.write_text(json.dumps([{"type": "text", "text": text} for text in texts]))

    def ref(self):
        return self.snip("snapshot")["inbox"][0]["ref"]

    def write_image(self, data=PNG, *, filename="clipboard.png", mime="image/png"):
        source = self.root / filename
        source.write_bytes(data)
        self.history.write_text(json.dumps([{"type": "image", "path": str(source), "mime": mime}]))
        return source

    def write_bundle(self, *items, categories=()):
        bundle = self.root / "bundle.json"
        bundle.write_text(json.dumps({"format": "snip", "version": 1, "categories": list(categories), "items": items}))
        return bundle, bundle.with_name(bundle.name + ".images")

    def image_record(self, path, **fields):
        return {"kind": "image", "title": "Attachment", "path": path,
                "contentHash": hashlib.sha256(repr(path).encode()).hexdigest(), **fields}

    def write_config(self, value):
        self.config.write_text(json.dumps(value))

    def executable(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o700)
        return path

    def paste_stub(self, *, bundled=False):
        for name in ("wl-copy", "wtype"):
            self.executable(name, "exit 0")
        directory = self.bin
        if bundled:
            self.env["OMARCHY_PATH"] = str(self.root / "omarchy")
            directory = Path(self.env["OMARCHY_PATH"]) / "bin"
            directory.mkdir(parents=True)
        stub = directory / "omarchy-clipboard-paste-file"
        stub.write_text('''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import stat
import sys
path = Path(sys.argv[-1])
root = Path(os.environ['HOME'])
(root / 'paste-args.json').write_text(json.dumps([sys.argv[1:], stat.S_IMODE(path.stat().st_mode)]))
(root / 'paste-bytes').write_bytes(path.read_bytes())
''')
        stub.chmod(0o700)
        return stub

    def add_text(self, body, category=None, *, pinned=False):
        args = ["--category", category] if category is not None else []
        if pinned:
            args.append("--pin")
        return self.snip("add", "--stdin", *args, stdin=body)

    def tab_orders(self, snapshot=None):
        data = self.snip("snapshot") if snapshot is None else snapshot
        items = data["items"]
        return {
            None: [item["title"] for item in items if item["pinned"]],
            **{tab["name"]: [item["title"] for item in items if item["categoryId"] == tab["id"]]
               for tab in data["categories"]},
        }

    def test_library_workflow(self):
        fresh = self.snip("snapshot")
        self.assertEqual(fresh["categories"], [])
        self.assertEqual(fresh["items"], [])
        category = self.snip("create-category", "Prompts")["id"]
        self.write_history("alpha body", "beta body")
        for entry in self.snip("snapshot")["inbox"]:
            self.snip("save-inbox", "--ref", entry["ref"], category)
        self.write_history("clipboard value")

        snapshot = self.snip("snapshot")
        self.assertEqual(snapshot["categories"][0]["name"], "Prompts")
        self.assertEqual(len(snapshot["items"]), 2)
        self.assertEqual(len(snapshot["inbox"]), 1)
        self.assertEqual(snapshot["clipboardFile"], str(self.history))

        ref = snapshot["inbox"][0]["ref"]
        self.snip("pin-inbox", "--ref", ref)
        snapshot = self.snip("snapshot")
        self.assertEqual(len(snapshot["items"]), 3)
        pinned = [item for item in snapshot["items"] if item["pinned"]]
        self.assertEqual(len(pinned), 1)

        self.snip("toggle-pin", pinned[0]["id"])
        snapshot = self.snip("snapshot")
        self.assertEqual(len(snapshot["items"]), 2)
        self.assertFalse(any(item["pinned"] for item in snapshot["items"]))

        self.snip("save-inbox", "--ref", ref, category)
        snapshot = self.snip("snapshot")
        saved = [item for item in snapshot["items"] if item["body"] == "clipboard value"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["categoryName"], "Prompts")

        self.env["EDITOR"] = str(self.executable(
            "fake-editor", r'''printf '# Edited title\n\nedited body\n' > "$1"'''
        ))
        self.snip("edit", saved[0]["id"])
        snapshot = self.snip("snapshot")
        edited = next(item for item in snapshot["items"] if item["id"] == saved[0]["id"])
        self.assertEqual((edited["title"], edited["body"]), ("Edited title", "edited body"))

        self.snip("create-category", "Later")
        snapshot = self.snip("snapshot")
        self.assertIn("Later", [tab["name"] for tab in snapshot["categories"]])

        self.snip("save-inbox-new", "--ref", ref, "Scratch")
        snapshot = self.snip("snapshot")
        scratch = next(tab for tab in snapshot["categories"] if tab["name"] == "Scratch")
        self.assertTrue(any(item["body"] == "clipboard value" and item["categoryName"] == "Scratch"
                            for item in snapshot["items"]))

        self.snip("delete-category", scratch["id"])
        snapshot = self.snip("snapshot")
        self.assertNotIn("Scratch", [tab["name"] for tab in snapshot["categories"]])
        moved = next(item for item in snapshot["items"] if item["body"] == "clipboard value")
        self.assertTrue(moved["pinned"])
        self.assertIsNone(moved["categoryId"])

        self.snip("delete", moved["id"])
        snapshot = self.snip("snapshot")
        self.assertNotIn(moved["id"], [item["id"] for item in snapshot["items"]])

    def test_clipboard_default_ignores_xdg_state_home(self):
        self.env.pop("SNIP_CLIPBOARD_FILE")
        default_path = self.root / ".local/state/omarchy/clipboard-history.json"
        default_path.parent.mkdir(parents=True)
        default_path.write_text(self.history.read_text())
        snapshot = self.snip("snapshot")
        self.assertEqual(snapshot["clipboardFile"], str(default_path))
        self.assertEqual(snapshot["inbox"][0]["body"], "clipboard value")

    def test_config_defaults_and_paths(self):
        self.env["SNIP_CONFIG_FILE"] = self.config.name
        self.env["SNIP_CLIPBOARD_FILE"] = self.history.name
        config = self.snip("config")
        self.assertEqual({key: config[key] for key in DEFAULTS}, DEFAULTS)
        self.assertEqual(config["warnings"], [])
        self.assertEqual(config["configFile"], str(self.config))
        self.assertFalse(config["hasDefaultTerminal"])
        self.assertFalse(Path(self.env["SNIP_DATA_DIR"]).exists())
        self.assertEqual(self.snip("snapshot")["clipboardFile"], str(self.history))

        self.executable("xdg-terminal-exec", "exit 0")
        self.assertTrue(self.snip("config")["hasDefaultTerminal"])
        self.env.pop("SNIP_CONFIG_FILE")
        xdg_config = Path(self.env["XDG_CONFIG_HOME"]) / "snip/config.json"
        xdg_config.parent.mkdir(parents=True)
        xdg_config.write_text('{"startInSearch": true}')
        config = self.snip("config")
        self.assertEqual(config["configFile"], str(xdg_config))
        self.assertTrue(config["startInSearch"])
        self.env["XDG_CONFIG_HOME"] = ""
        self.assertEqual(self.snip("config")["configFile"], str(self.root / ".config/snip/config.json"))

    def test_config_accepts_reorder_defaults_and_overrides(self):
        config = self.snip("config")
        self.assertEqual(config["keys"]["moveUp"], ["Shift+K"])
        self.assertEqual(config["keys"]["moveDown"], ["Shift+J"])
        self.assertEqual(config["warnings"], [])

        self.write_config({"keys": {"moveUp": ["Ctrl+Up"], "moveDown": []}})
        config = self.snip("config")
        self.assertEqual(config["keys"]["moveUp"], ["Ctrl+Up"])
        self.assertEqual(config["keys"]["moveDown"], [])
        self.assertEqual(config["warnings"], [])

    def test_config_merges_per_action(self):
        overrides = {
            "startInSearch": True,
            "terminal": ["custom-terminal", "-e"],
            "editor": "my-editor --wait",
            "keys": {"up": ["Ctrl+U"], "down": [], "search": ["Ctrl++"]},
        }
        self.write_config(overrides)
        config = self.snip("config")
        self.assertEqual(config["warnings"], [])
        self.assertEqual(config["keys"], {**DEFAULTS["keys"], **overrides["keys"]})
        for key in ("startInSearch", "terminal", "editor"):
            self.assertEqual(config[key], overrides[key])

    def test_config_warns_and_falls_back_for_invalid_values(self):
        self.write_config({
            "extra": True,
            "startInSearch": 1,
            "terminal": ["terminal", 1],
            "editor": "'unterminated",
            "keys": {"up": "Up", "down": ["Hyper+J"], "paste": ["F2", None],
                     "copy": ["Ctrl+Ctrl+C"], "back": [""], "close": ["Ctrl+"], "noAction": []},
        })
        config = self.snip("config")
        self.assertEqual({key: config[key] for key in DEFAULTS}, DEFAULTS)
        for option in ("extra", "startInSearch", "terminal", "editor", "keys.up", "keys.down",
                       "keys.paste", "keys.copy", "keys.back", "keys.close", "noAction"):
            self.assertTrue(any(option in warning for warning in config["warnings"]), option)

    def test_config_leaves_qt_key_validation_to_overlay(self):
        keys = {"up": ["Foo", "Up"], "back": ["Key_Escape"]}
        self.write_config({"keys": keys})
        config = self.snip("config")
        self.assertEqual(config["keys"], {**DEFAULTS["keys"], **keys})
        self.assertEqual(config["warnings"], [])

    def test_config_handles_unreadable_or_non_object_json(self):
        for data in (b"{", b"\xff", b"[1]", b'{"keys": null}'):
            with self.subTest(data=data):
                self.config.write_bytes(data)
                config = self.snip("config")
                self.assertEqual({key: config[key] for key in DEFAULTS}, DEFAULTS)
                self.assertEqual(len(config["warnings"]), 1)

    def test_config_reports_conflicts_in_default_action_order(self):
        self.write_config({"keys": {"back": ["Backtab"], "down": ["Up", "Alt+Ctrl+X"],
                                    "up": ["Up", "Ctrl+Alt+x"]}})
        config = self.snip("config")
        self.assertEqual(config["keys"]["down"], ["Up", "Alt+Ctrl+X"])
        self.assertEqual(len(config["warnings"]), 3)
        self.assertTrue(all("both up and down; up wins" in warning for warning in config["warnings"][:2]))
        self.assertIn("both prevTab and back; prevTab wins", config["warnings"][2])

    def test_editor_resolution_order_and_temp_file_cleanup(self):
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        for name in ("visual-editor", "env-editor", "nvim", "vim", "nano"):
            self.executable(name, r'''printf '# Edited\n\n%s\n' "$0" > "$1"''')
        self.executable("config editor", r'''printf '# Edited\n\n%s\n' "$1" > "$2"''')
        self.write_config({"editor": '"config editor" config-won'})
        self.env.update(VISUAL="visual-editor", EDITOR="env-editor")
        for name in ("config editor", "visual-editor", "env-editor", "nvim", "vim", "nano"):
            with self.subTest(editor=name):
                self.snip("edit", item_id)
                expected = "config-won" if name == "config editor" else str(self.bin / name)
                self.assertEqual(self.snip("snapshot")["items"][0]["body"], expected)
                self.assertEqual(list(self.runtime.iterdir()), [])
                (self.bin / name).unlink()
        self.assertIn("No editor found", self.snip("edit", item_id, success=False))

    def test_edit_does_not_overwrite_a_snippet_that_reused_the_id(self):
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        self.env["EDITOR"] = str(self.executable("racing-editor", f'''
"{SNIP}" delete {item_id} >/dev/null
printf 'newer snippet' | "{SNIP}" add --stdin --title Newer >/dev/null
printf '# Edited\\n\\nedited text\\n' > "$1"'''))
        self.assertIn("changed or was deleted", self.snip("edit", item_id, success=False))
        (item,) = self.snip("snapshot")["items"]
        self.assertEqual((item["id"], item["body"]), (item_id, "newer snippet"))
        (kept,) = self.runtime.iterdir()
        self.assertIn("edited text", kept.read_text())

    def test_refs_survive_reordering_and_stale_refs_are_rejected(self):
        ref = self.ref()
        self.assertEqual(ref, hashlib.sha256(b"text\0clipboard value").hexdigest())
        self.assertNotIn("historyIndex", self.snip("snapshot")["inbox"][0])
        self.write_history("new clipboard entry", "clipboard value")
        self.snip("pin-inbox", "--ref", ref)
        self.assertEqual(self.snip("snapshot")["items"][0]["body"], "clipboard value")
        category = self.snip("create-category", "Existing")["id"]
        self.write_history("new clipboard entry")
        for command in (("pin-inbox",), ("save-inbox", category), ("save-inbox-new", "Stale"), ("paste",)):
            with self.subTest(command=command):
                error = self.snip(command[0], "--ref", ref, *command[1:], success=False)
                self.assertEqual(error.strip(), "snip: That clipboard item is no longer in history")
        self.assertEqual([tab["name"] for tab in self.snip("snapshot")["categories"]], ["Existing"])

    def test_large_text_paste_uses_private_temp_file_and_updates_last_used(self):
        bundled = self.paste_stub(bundled=True)
        self.executable(bundled.name, "exit 99")
        body = "é" * (512 * 1024 - 1) + "\n\n"
        self.write_history(body)
        ref = self.ref()
        self.snip("paste", "--ref", ref, "--copy-only")
        argv, mode = json.loads((self.root / "paste-args.json").read_text())
        self.assertEqual(argv[:2], ["--copy-only", "text/plain;charset=utf-8"])
        self.assertEqual(Path(argv[2]).parent, self.runtime)
        self.assertEqual(mode, 0o600)
        self.assertEqual((self.root / "paste-bytes").read_bytes(), body.encode())
        self.assertFalse(Path(argv[2]).exists())
        item_id = self.snip("pin-inbox", "--ref", ref)["id"]
        self.env.pop("XDG_RUNTIME_DIR")
        self.env["TMPDIR"] = str(self.root)
        self.snip("paste", "--id", item_id)
        argv, _ = json.loads((self.root / "paste-args.json").read_text())
        self.assertEqual(argv[0], "text/plain;charset=utf-8")
        self.assertEqual(Path(argv[1]).parent, self.root)
        self.assertFalse(Path(argv[1]).exists())
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db:
            stamp = db.execute("SELECT last_used_at FROM items WHERE id = ?", (item_id,)).fetchone()[0]
        self.assertIsNotNone(stamp)

    def test_paste_failures_are_one_line_and_clean_up(self):
        ref = self.ref()
        self.assertIn("omarchy-clipboard-paste-file not found", self.snip("paste", "--ref", ref, success=False))
        stub = self.paste_stub()
        (self.bin / "wl-copy").unlink()
        self.assertIn("wl-copy not found", self.snip("paste", "--ref", ref, success=False))
        self.executable("wl-copy", "exit 0")
        (self.bin / "wtype").unlink()
        self.assertIn("wtype not found", self.snip("paste", "--ref", ref, success=False))
        for status in (0, 7):
            self.executable(stub.name, f"printf 'error\\nextra\\n' >&2; exit {status}")
            error = self.snip("paste", "--ref", ref, "--copy-only", success=False)
            self.assertEqual(error.splitlines(), ["snip: Omarchy could not copy the item; check wl-copy"])
            self.assertEqual(list(self.runtime.iterdir()), [])
        for selectors in ((), ("--ref", ref, "--id", 1)):
            self.assertNotEqual(self.run_snip("paste", *selectors).returncode, 0)

    def test_only_non_copy_paste_failures_notify(self):
        notice = self.root / "notification"
        self.executable("notify-send", '''printf '%s\\n' "$@" > "$HOME/notification"
printf 'ignore this error\\n' >&2
exit 1''')
        message = "That clipboard item is no longer in history"
        self.assertEqual(self.snip("paste", "--ref", "stale", "--copy-only", success=False).strip(),
                         f"snip: {message}")
        self.assertFalse(notice.exists())
        self.assertEqual(self.snip("paste", "--ref", "stale", success=False).splitlines(),
                         [f"snip: {message}"])
        self.assertEqual(notice.read_text().splitlines(), ["-a", "Snip", "Snip could not paste", message])
        notice.unlink()
        self.paste_stub()
        self.snip("paste", "--ref", self.ref())
        self.assertFalse(notice.exists())

    def test_image_is_copied_with_sniffed_type_and_survives_source_changes(self):
        self.paste_stub()
        source = self.write_image(filename="clipboard.jpg", mime="image/jpeg")
        inbox = self.snip("snapshot")["inbox"][0]
        ref = inbox["ref"]
        self.assertEqual(ref, hashlib.sha256(f"image\0{source}".encode()).hexdigest())
        self.assertEqual(inbox["subtitle"], "JPEG · 1×1 · 0 KB")
        self.snip("paste", "--ref", ref)
        argv, _ = json.loads((self.root / "paste-args.json").read_text())
        self.assertEqual(argv, ["image/jpeg", str(source)])
        item_id = self.snip("pin-inbox", "--ref", ref)["id"]
        item = self.snip("snapshot")["items"][0]
        owned = Path(item["path"])
        self.assertEqual(owned, Path(self.env["SNIP_DATA_DIR"]) / "images" / f"{ref}.png")
        self.assertEqual(item["mime"], "image/png")
        self.assertEqual(owned.stat().st_mode & 0o777, 0o600)
        source.write_bytes(OTHER_PNG)
        self.assertEqual(owned.read_bytes(), PNG)
        source.unlink()
        snapshot = self.snip("snapshot")
        self.assertTrue(snapshot["inbox"][0]["imageMissing"])
        self.assertFalse(snapshot["items"][0]["imageMissing"])
        self.snip("paste", "--id", item_id, "--copy-only")
        argv, _ = json.loads((self.root / "paste-args.json").read_text())
        self.assertEqual(argv, ["--copy-only", "image/png", str(owned)])
        self.assertEqual((self.root / "paste-bytes").read_bytes(), PNG)
        self.snip("toggle-pin", item_id)
        self.assertFalse(owned.exists())
        self.assertEqual(self.snip("snapshot")["items"], [])

    def test_deleting_a_shared_image_only_unlinks_last_reference(self):
        source = self.write_image()
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        owned = Path(self.snip("snapshot")["items"][0]["path"])
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db, db:
            cursor = db.execute(
                "INSERT INTO items(kind, title, path, content_hash, position) VALUES ('image', ?, ?, ?, 1)",
                ("Also used", str(owned), "fixture-hash"),
            )
            other_id = cursor.lastrowid
        self.snip("delete", item_id)
        self.assertEqual(owned.read_bytes(), PNG)
        self.snip("delete", other_id)
        self.assertFalse(owned.exists())
        self.assertTrue(source.is_file())

    def test_missing_saved_image_is_reported(self):
        self.write_image()
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        Path(self.snip("snapshot")["items"][0]["path"]).unlink()
        self.assertTrue(self.snip("snapshot")["items"][0]["imageMissing"])
        error = self.snip("paste", "--id", item_id, success=False)
        self.assertEqual(error.strip(), "snip: Image file missing")
        self.snip("delete", item_id)

    def test_non_image_inbox_save_is_rejected_without_writing(self):
        self.write_image(b"not an image")
        error = self.snip("save-inbox-new", "--ref", self.ref(), "Shots", success=False)
        self.assertEqual(error.strip(), "snip: Not a supported image")
        snapshot = self.snip("snapshot")
        self.assertEqual(snapshot["items"], [])
        self.assertEqual(snapshot["categories"], [])
        self.assertEqual(list((Path(self.env["SNIP_DATA_DIR"]) / "images").glob("*")), [])

    def test_resaving_replaces_existing_target_and_updates_path_and_mime(self):
        source = self.write_image()
        ref = self.ref()
        directory = Path(self.env["SNIP_DATA_DIR"]) / "images"
        directory.mkdir()
        target = directory / f"{ref}.png"
        target.write_bytes(b"invalid old contents")
        with target.open("rb") as old_target:
            item_id = self.snip("pin-inbox", "--ref", ref)["id"]
            self.assertEqual(target.read_bytes(), PNG)
            self.assertEqual(old_target.read(), b"invalid old contents")
        source.write_bytes(OTHER_PNG)
        self.assertEqual(self.snip("pin-inbox", "--ref", ref)["id"], item_id)
        self.assertEqual(target.read_bytes(), OTHER_PNG)

        source.write_bytes(GIF)
        self.assertEqual(self.snip("pin-inbox", "--ref", ref)["id"], item_id)
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db:
            path, mime = db.execute("SELECT path, mime FROM items WHERE id = ?", (item_id,)).fetchone()
        self.assertEqual(mime, "image/gif")
        self.assertEqual(Path(path), directory / f"{ref}.gif")
        self.assertEqual(Path(path).read_bytes(), GIF)

    def test_legacy_managed_hard_link_is_rejected_until_saved_again(self):
        self.paste_stub()
        source = self.write_image()
        ref = self.ref()
        item_id = self.snip("pin-inbox", "--ref", ref)["id"]
        owned = Path(self.snip("snapshot")["items"][0]["path"])
        owned.unlink()
        owned.hardlink_to(source)
        (item,) = self.snip("snapshot")["items"]
        self.assertTrue(item["imageMissing"])
        self.assertEqual(item["subtitle"], "PNG · file missing")
        for flags in ((), ("--copy-only",)):
            error = self.snip("paste", "--id", item_id, *flags, success=False)
            self.assertIn("Image file missing", error)
        self.assertFalse((self.root / "paste-args.json").exists())
        export = self.root / "export" / "library.json"
        export.parent.mkdir()
        result = self.run_snip("export", "--output", export)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(export.read_text())["items"], [])
        self.assertFalse(export.with_suffix(".images").exists())
        # Saving it again from the Inbox replaces the link with a private copy.
        self.assertEqual(self.snip("pin-inbox", "--ref", ref)["id"], item_id)
        self.assertEqual(owned.stat().st_nlink, 1)
        self.assertEqual(source.stat().st_nlink, 1)
        self.assertFalse(self.snip("snapshot")["items"][0]["imageMissing"])

    def test_legacy_managed_copy_uses_sniffed_mime(self):
        self.paste_stub()
        self.write_image()
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        owned = Path(self.snip("snapshot")["items"][0]["path"])
        legacy = owned.with_suffix(".jpg")
        owned.rename(legacy)
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db, db:
            db.execute("UPDATE items SET path = ?, mime = 'image/jpeg' WHERE id = ?", (str(legacy), item_id))
        (item,) = self.snip("snapshot")["items"]
        self.assertFalse(item["imageMissing"])
        self.assertEqual(item["subtitle"], "PNG · 1×1 · 0 KB")
        self.snip("paste", "--id", item_id)
        argv, _ = json.loads((self.root / "paste-args.json").read_text())
        self.assertEqual(argv, ["image/png", str(legacy)])
        self.assertEqual((self.root / "paste-bytes").read_bytes(), PNG)

    def test_unmanaged_or_unsupported_saved_image_can_be_deleted_but_not_pasted(self):
        self.paste_stub()
        outside = self.root / "outside.png"
        outside.write_bytes(PNG)
        self.write_image()
        data_dir = Path(self.env["SNIP_DATA_DIR"])
        directory = data_dir / "images"
        link = directory / "link.png"
        not_an_image = directory / "text.png"
        not_a_file = directory / "folder.png"
        managed_image = runpy.run_path(str(SNIP))["managed_image"]
        for path in (outside, link, not_an_image, not_a_file):
            with self.subTest(path=path):
                item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
                owned = Path(self.snip("snapshot")["items"][0]["path"])
                if path == link:
                    link.symlink_to(outside)
                elif path == not_an_image:
                    not_an_image.write_bytes(b"not an image")
                elif path == not_a_file:
                    not_a_file.mkdir()
                owned.unlink()
                with closing(sqlite3.connect(data_dir / "snip.db")) as db, db:
                    db.execute("UPDATE items SET path = ? WHERE id = ?", (str(path), item_id))
                if path != not_an_image:
                    with (patch.dict(managed_image.__globals__, DATA_DIR=data_dir),
                          patch("builtins.open") as builtin_open, patch("os.open") as os_open):
                        self.assertIsNone(managed_image(str(path)))
                        builtin_open.assert_not_called()
                        os_open.assert_not_called()
                (item,) = self.snip("snapshot")["items"]
                self.assertTrue(item["imageMissing"])
                self.assertEqual(item["subtitle"], "PNG · file missing")
                for flags in ((), ("--copy-only",)):
                    error = self.snip("paste", "--id", item_id, *flags, success=False)
                    self.assertEqual(error.strip(), "snip: Image file missing")
                self.assertFalse((self.root / "paste-args.json").exists())
                self.snip("delete", item_id)
                self.assertEqual(self.snip("snapshot")["items"], [])
                self.assertEqual(outside.read_bytes(), PNG)

    def test_image_over_size_limit_is_rejected(self):
        source = self.write_image()
        with source.open("r+b") as image:
            image.truncate(64 * 1024 * 1024 + 1)
        error = self.snip("pin-inbox", "--ref", self.ref(), success=False)
        self.assertEqual(error.strip(), "snip: Image exceeds the 64 MiB size limit")
        self.assertEqual(self.snip("snapshot")["items"], [])
        self.assertEqual(list((Path(self.env["SNIP_DATA_DIR"]) / "images").glob("*")), [])

    def test_streaming_size_limit_keeps_existing_target_and_cleans_up(self):
        store_image = runpy.run_path(str(SNIP))["store_image"]
        data_dir = self.root / "data"
        data_dir.mkdir()
        with patch.dict(store_image.__globals__, DATA_DIR=data_dir, MAX_IMAGE_BYTES=len(PNG)):
            source = io.BytesIO(PNG)
            target, mime = store_image(source, "a" * 64)
            self.assertFalse(source.closed)
            self.assertEqual(mime, "image/png")
            self.assertEqual(Path(target).read_bytes(), PNG)
            with self.assertRaisesRegex(ValueError, "Image exceeds the 64 MiB size limit"):
                store_image(io.BytesIO(OTHER_PNG + b"!"), "a" * 64)
            self.assertEqual(Path(target).read_bytes(), PNG)
            self.assertEqual(list((data_dir / "images").iterdir()), [Path(target)])

    def test_sniff_image_supported_signatures(self):
        sniff_image = runpy.run_path(str(SNIP))["sniff_image"]
        for header, mime, suffix in (
            (PNG, "image/png", ".png"), (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
            (b"GIF87a", "image/gif", ".gif"), (b"GIF89a", "image/gif", ".gif"),
            (b"RIFF\x04\0\0\0WEBP", "image/webp", ".webp"), (b"BM", "image/bmp", ".bmp"),
            (b"II*\0", "image/tiff", ".tiff"), (b"MM\0*", "image/tiff", ".tiff"),
        ):
            with self.subTest(header=header):
                self.assertEqual(sniff_image(header), (mime, suffix))
        for header in (b"", b"RIFF\x04\0\0\0WAVE", b"\x89PNG", b"GIF88a", b"II+\0"):
            self.assertIsNone(sniff_image(header))

    def test_baseline_database_migrates_in_place_and_preserves_rows(self):
        source = self.write_image()
        data_dir = Path(self.env["SNIP_DATA_DIR"])
        data_dir.mkdir()
        missing = str(self.root / "missing.png")
        invalid = self.root / "invalid.png"
        invalid.write_bytes(b"not an image")
        original = [(10, "text", "Snippet", "example", "", "text/plain", "fixture-text", 1),
                    (11, "image", "Screenshot", "", str(source), "image/jpeg", hashlib.sha256(f"image\0{source}".encode()).hexdigest(), 0),
                    (12, "image", "Missing", "", missing, "image/png", hashlib.sha256(f"image\0{missing}".encode()).hexdigest(), 1),
                    (13, "image", "Invalid", "", str(invalid), "image/png", hashlib.sha256(f"image\0{invalid}".encode()).hexdigest(), 0)]
        with closing(sqlite3.connect(data_dir / "snip.db")) as db:
            db.executescript((REPO / "tests/baseline-schema.sql").read_text())
            with db:
                db.execute("INSERT INTO categories(id, name, sort_order) VALUES (4, 'Examples', 1)")
                db.execute("INSERT INTO metadata VALUES ('legacy_migrated', '2026-01-01')")
                db.executemany("INSERT INTO items(id, kind, title, body, path, mime, content_hash, pinned, category_id) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 4)", original)
            snapshot = self.snip("snapshot")
            self.assertEqual(snapshot["categories"], [{"id": 4, "name": "Examples", "sortOrder": 1}])
            self.assertEqual(len(snapshot["items"]), len(original))
            rows = db.execute("SELECT id, kind, title, body, path, mime, content_hash, pinned FROM items ORDER BY id").fetchall()
            self.assertEqual(rows[0], original[0])
            self.assertEqual(rows[2:], original[2:])
            owned = Path(rows[1][4])
            self.assertTrue(owned.is_relative_to(data_dir / "images"))
            self.assertEqual(owned.read_bytes(), PNG)
            self.assertEqual(owned.stat().st_nlink, 1)
            self.assertEqual(rows[1], (*original[1][:4], str(owned), "image/png", *original[1][6:]))
            self.assertEqual(list(owned.parent.iterdir()), [owned])
            missing_paths = {item["path"] for item in snapshot["items"] if item.get("imageMissing")}
            self.assertEqual(missing_paths, {missing, str(invalid)})
            self.assertEqual(dict(db.execute("SELECT key, value FROM metadata")),
                             {"legacy_migrated": "2026-01-01", "schema_version": "3"})
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(self.snip("snapshot"), snapshot)

    def test_schema_2_migration_preserves_order_in_every_tab(self):
        data_dir = Path(self.env["SNIP_DATA_DIR"])
        data_dir.mkdir()
        earlier, later = "2026-01-01 00:00:00", "2026-01-02 00:00:00"
        with closing(sqlite3.connect(data_dir / "snip.db")) as db:
            db.executescript((REPO / "tests/baseline-schema.sql").read_text())
            with db:
                # Version 2 moved image files; its table definitions are still the baseline's.
                db.execute("INSERT INTO metadata VALUES ('schema_version', '2')")
                db.execute("INSERT INTO categories(id, name, sort_order) VALUES (1, 'A', 1), (2, 'B', 2)")
                db.executemany(
                    "INSERT INTO items(id, category_id, kind, title, content_hash, pinned, updated_at, last_used_at) "
                    "VALUES (?, ?, 'text', ?, ?, ?, ?, ?)",
                    [(1, 1, "Used", "a", 1, earlier, later),
                     (2, 2, "Pinned only by flag", "b", 1, later, None),
                     (3, 1, "Edited after use", "c", 1, later, earlier),
                     (4, 1, "Older ID", "d", 0, later, None),
                     (5, 1, "Newer ID", "e", 0, later, None),
                     (6, 2, "Other tab", "f", 0, later, None)],
                )
            migrated = self.snip("snapshot")
            self.assertEqual(self.tab_orders(migrated), {
                None: ["Pinned only by flag", "Used", "Edited after use"],
                "A": ["Used", "Edited after use", "Newer ID", "Older ID"],
                "B": ["Pinned only by flag", "Other tab"],
            })
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone(), ("3",))
            self.assertEqual(self.snip("snapshot"), migrated)

    def test_snapshot_refuses_future_and_unreadable_schema(self):
        data_dir = Path(self.env["SNIP_DATA_DIR"])
        data_dir.mkdir()
        database = data_dir / "snip.db"
        database.write_bytes(b"not a database")
        self.assertEqual(self.snip("snapshot", success=False).splitlines(), ["snip: file is not a database"])
        database.unlink()
        with closing(sqlite3.connect(database)) as db:
            db.executescript("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                             "INSERT INTO metadata VALUES ('schema_version', '99');")
            self.assertEqual(self.snip("snapshot", success=False).splitlines(),
                             ["snip: Unsupported Snip schema version 99"])
            self.assertEqual(db.execute("SELECT value FROM metadata").fetchone(), ("99",))

    def test_new_and_resaved_items_go_to_the_top_of_their_group(self):
        older = self.add_text("Older", "Work")
        self.add_text("Pinned", "Work", pinned=True)
        self.add_text("Newer", "Work")
        self.assertEqual(self.tab_orders()["Work"], ["Pinned", "Newer", "Older"])
        self.snip("used", older["id"])
        self.assertEqual(self.add_text("Older", "Work")["id"], older["id"])
        self.assertEqual(self.tab_orders()["Work"], ["Pinned", "Older", "Newer"])

        self.write_history("First Inbox", "Second Inbox", "Older", "Pinned")
        refs = {row["title"]: row["ref"] for row in self.snip("snapshot")["inbox"]}
        self.snip("save-inbox-new", "--ref", refs["First Inbox"], "New tab")
        self.snip("save-inbox-new", "--ref", refs["Second Inbox"], "New tab")
        self.assertEqual(self.tab_orders()["New tab"], ["Second Inbox", "First Inbox"])
        for title in ("First Inbox", "Older"):
            self.snip("save-inbox", "--ref", refs[title], older["categoryId"])
        self.assertEqual(self.tab_orders()["Work"], ["Pinned", "Older", "First Inbox", "Newer"])
        self.snip("pin-inbox", "--ref", refs["Second Inbox"])
        self.assertEqual(self.tab_orders()[None], ["Second Inbox", "Pinned"])
        self.snip("pin-inbox", "--ref", refs["Pinned"])
        self.assertEqual(self.tab_orders()[None], ["Pinned", "Second Inbox"])
        self.snip("save-inbox", "--ref", refs["Second Inbox"], older["categoryId"])
        self.assertEqual(self.tab_orders()["Work"], ["Second Inbox", "Pinned", "Older", "First Inbox", "Newer"])

    def test_pin_and_unpin_go_to_the_top_of_the_destination_group(self):
        item = self.add_text("Move me", "Work")
        self.add_text("Unpinned", "Work")
        self.add_text("Work pin", "Work", pinned=True)
        outside = self.add_text("Pinned only")
        self.snip("toggle-pin", item["id"])
        self.assertEqual(self.tab_orders(), {
            None: ["Move me", "Pinned only", "Work pin"], "Work": ["Move me", "Work pin", "Unpinned"],
        })
        self.snip("toggle-pin", item["id"])
        self.assertEqual(self.tab_orders()["Work"], ["Work pin", "Move me", "Unpinned"])
        self.snip("toggle-pin", outside["id"])
        self.assertEqual(self.tab_orders()[None], ["Work pin"])
        self.assertNotIn(outside["id"], [row["id"] for row in self.snip("snapshot")["items"]])

    def test_use_paste_copy_and_edit_do_not_reorder(self):
        item = self.add_text("First", "Work")
        second = self.add_text("Second", "Work")
        self.add_text("Third", "Work")
        self.paste_stub()
        for args in (("used", item["id"]), ("paste", "--id", second["id"], "--copy-only"),
                     ("paste", "--id", item["id"])):
            self.snip(*args)
            self.assertEqual(self.tab_orders()["Work"], ["Third", "Second", "First"])
        self.env["EDITOR"] = str(self.executable(
            "fake-editor", r'''printf '# Edited\n\nNew body\n' > "$1"'''
        ))
        self.snip("edit", item["id"])
        self.assertEqual(self.tab_orders()["Work"], ["Third", "Second", "Edited"])

    def test_swap_returns_snapshot_and_leaves_other_items_in_relative_order(self):
        first = self.add_text("A", "Work", pinned=True)
        self.add_text("B", "Other", pinned=True)
        second = self.add_text("C", "Work", pinned=True)
        self.add_text("D", "Other", pinned=True)
        unpinned = self.add_text("E", "Work")
        before = self.snip("snapshot")
        for args, error in (
            ((first["id"], 99), "snippet no longer exists"),
            ((2**63, second["id"]), "snippet no longer exists"),
            ((first["id"], first["id"]), "choose two different snippets to swap"),
            ((second["id"], unpinned["id"]), "cannot swap pinned and unpinned snippets"),
        ):
            rejected = self.run_snip("swap-order", *args)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(rejected.stdout, "")
            self.assertEqual(rejected.stderr.splitlines(), [f"snip: {error}"])
            self.assertEqual(self.snip("snapshot"), before)
        swapped = self.snip("swap-order", first["id"], second["id"])
        self.assertEqual(swapped, self.snip("snapshot"))
        self.assertEqual(self.tab_orders(swapped), {
            None: ["D", "A", "B", "C"], "Work": ["A", "C", "E"], "Other": ["D", "B"],
        })

    def test_deleted_tab_moves_to_pinned_as_a_block_in_display_order(self):
        first = self.add_text("Pin 1", "Work", pinned=True)
        second = self.add_text("Pin 2", "Work", pinned=True)
        self.add_text("Unpinned 1", "Work")
        self.add_text("Unpinned 2", "Work")
        self.add_text("Keep 1", "Other", pinned=True)
        self.add_text("Keep 2")
        self.snip("swap-order", first["id"], second["id"])
        moved = self.tab_orders()["Work"]
        self.assertEqual(self.snip("delete-category", first["categoryId"])["moved"], len(moved))
        self.assertEqual(self.tab_orders(), {None: moved + ["Keep 2", "Keep 1"], "Other": ["Keep 1"]})

    def test_positions_are_unique_after_import_and_concurrent_writes(self):
        titles = [f"Imported {index}" for index in range(128)]
        source = self.root / "Work.md"
        source.write_text("".join(f"## {title}\n{title} body\n\n" for title in titles))
        self.assertEqual(self.snip("import", source), {"imported": len(titles), "skipped": 0})
        first, second = [item["id"] for item in self.snip("snapshot")["items"][:2]]
        with ThreadPoolExecutor(max_workers=6) as pool:
            inserts = [pool.submit(self.add_text, f"Added {index}", "Work") for index in range(16)]
            swaps = [pool.submit(self.snip, "swap-order", first, second) for _ in range(5)]
            for task in inserts + swaps:
                task.result()
        self.assertEqual(self.tab_orders()["Work"][16:], [titles[1], titles[0], *titles[2:]])
        swapped = self.snip("swap-order", first, second)
        self.assertEqual(self.tab_orders(swapped)["Work"][16:], titles)
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*), COUNT(DISTINCT position) FROM items").fetchone(), (144, 144))
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute("UPDATE items SET position = (SELECT position FROM items WHERE id = ?) WHERE id = ?",
                           (first, second))

    def test_doctor_reports_requirements_and_nonfatal_warnings(self):
        self.paste_stub(bundled=True)
        self.executable("wl-paste", "exit 0")
        self.executable("xdg-terminal-exec", "exit 0")
        hypr = Path(self.env["SNIP_HYPR_DIR"])
        hypr.mkdir()
        extras = self.root / "extras"
        extras.mkdir()
        (hypr / "linked").symlink_to(extras, target_is_directory=True)
        (extras / "cycle").symlink_to(hypr, target_is_directory=True)
        binding = extras / "bindings.lua"
        binding.write_text('o.rebind("SUPER + CTRL + V", "Snip", { panel = "themaxcoder.snip" })')
        result = self.run_snip("doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for label in ("Python", "omarchy-clipboard-paste-file", "wl-copy", "wl-paste", "wtype",
                      "xdg-terminal-exec", "Clipboard history", "Config", "Database (schema 3)", "Hyprland binding"):
            self.assertIn(f"✓ {label}", result.stdout)

        self.history.write_text("not JSON")
        self.write_config({"unknown": True})
        (self.bin / "xdg-terminal-exec").unlink()
        binding.write_text('local panel = "themaxcoder.snip.old"')
        (hypr / "ignored.txt").write_text("themaxcoder.snip")
        (hypr / "broken.conf").symlink_to(self.root / "missing.conf")
        result = self.run_snip("doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for message in ("✗ xdg-terminal-exec", "Enable omarchy.clipboard", "✗ Config warning",
                        'o.rebind("SUPER + CTRL + V", "Snip", { panel = "themaxcoder.snip" })'):
            self.assertIn(message, result.stdout)
        self.assertIn("✗ Hyprland binding", result.stdout)

        self.env.pop("SNIP_HYPR_DIR")
        default_hypr = Path(self.env["XDG_CONFIG_HOME"]) / "hypr"
        default_hypr.mkdir(parents=True)
        conf = extras / "defaults.conf"
        conf.write_text("bind = SUPER CTRL, V, exec, omarchy-shell shell toggle themaxcoder.snip {}")
        (default_hypr / "bindings.conf").symlink_to(conf)
        self.assertIn("✓ Hyprland binding", self.run_snip("doctor").stdout)
        self.env["XDG_CONFIG_HOME"] = ""
        (self.root / ".config").mkdir()
        (self.root / ".config/hypr").symlink_to(default_hypr, target_is_directory=True)
        self.assertIn("✓ Hyprland binding", self.run_snip("doctor").stdout)

    def test_doctor_fails_without_requirements_or_on_broken_config_and_db(self):
        self.config.write_text("{")
        data_dir = Path(self.env["SNIP_DATA_DIR"])
        data_dir.mkdir()
        (data_dir / "snip.db").write_text("not a database")
        result = self.run_snip("doctor")
        self.assertNotEqual(result.returncode, 0)
        for label in ("omarchy-clipboard-paste-file", "wl-copy", "wl-paste", "wtype", "Config", "Database (schema 3)"):
            self.assertIn(f"✗ {label} — ", result.stdout)

    def test_snapshots_and_last_used_writes_can_race(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            fresh = list(pool.map(lambda _: self.snip("snapshot"), range(6)))
            self.assertTrue(all(snapshot == fresh[0] for snapshot in fresh))
            item_id = self.snip("pin-inbox", "--ref", fresh[0]["inbox"][0]["ref"])["id"]
            self.paste_stub()
            commands = [("snapshot",), ("used", item_id), ("paste", "--id", item_id)] * 4
            list(pool.map(lambda args: self.snip(*args), commands))

    def test_editor_and_clipboard_capture_fail_with_one_line(self):
        item_id = self.snip("pin-inbox", "--ref", self.ref())["id"]
        self.env["EDITOR"] = str(self.executable("bad-editor", "printf 'line1\\nline2\\n' >&2; exit 17"))
        self.assertEqual(self.snip("edit", item_id, success=False).splitlines(),
                         ["snip: The editor could not finish editing the snippet"])
        self.assertEqual(list(self.runtime.iterdir()), [])
        self.assertIn("wl-paste not found", self.snip("add", "--title", "Fail", success=False))
        self.executable("wl-paste", "printf 'line1\\nline2\\n' >&2; exit 17")
        self.assertEqual(self.snip("add", "--title", "Fail", success=False).splitlines(),
                         ["snip: Could not read text from the clipboard with wl-paste"])

    def test_capture_clipboard_primary_and_stdin(self):
        self.executable("wl-paste", '''printf '%s\\n' "$@" > "$HOME/wl-paste-args"
case "$*" in *--primary*) printf 'selection text' ;; *) printf 'clipboard text' ;; esac''')
        clipboard = self.snip("add")
        self.assertEqual((clipboard["title"], clipboard["body"]), ("clipboard text", "clipboard text"))
        self.assertIsNone(clipboard["categoryId"])
        self.assertTrue(clipboard["pinned"])
        self.assertEqual(self.snip("snapshot")["categories"], [])
        self.assertEqual((self.root / "wl-paste-args").read_text().splitlines(),
                         ["--type", "text", "--no-newline"])
        primary = self.snip("add", "--primary", "--category", "Examples", "--title", "Selection")
        self.assertEqual((primary["title"], primary["body"]), ("Selection", "selection text"))
        self.assertIsNotNone(primary["categoryId"])
        self.assertFalse(primary["pinned"])
        self.assertIn("--primary", (self.root / "wl-paste-args").read_text().splitlines())
        (self.bin / "wl-paste").unlink()
        body = "\n# Démo\r\nline two\n\n"
        stdin_item = self.snip("add", "--stdin", "--category", "examples", "--pin", stdin=body)
        self.assertEqual(stdin_item["categoryId"], primary["categoryId"])
        self.assertEqual((stdin_item["title"], stdin_item["body"]), ("Démo", body[:-1]))
        self.assertTrue(stdin_item["pinned"])
        promoted = self.snip("add", "--stdin", stdin="selection text")
        self.assertEqual(promoted["id"], primary["id"])
        self.assertTrue(promoted["pinned"])
        self.assertIsNone(promoted["categoryId"])
        self.assertIn("No text to save", self.snip("add", "--stdin", stdin="\n ", success=False))
        self.assertNotEqual(self.run_snip("add", "--stdin", "--primary", stdin="x").returncode, 0)

    def test_capture_stdin_strips_exactly_one_trailing_newline(self):
        for source, expected in (
            ("snippet\n", "snippet"),
            ("snippet\r\n", "snippet"),
            ("snippet\n\n", "snippet\n"),
            ("snippet\r\n\r\n", "snippet\r\n"),
            ("snippet\r", "snippet\r"),
            ("snippet  \n", "snippet  "),
            ("snippet", "snippet"),
        ):
            with self.subTest(source=source):
                item = self.snip("add", "--stdin", stdin=source)
                self.assertEqual(item["body"], expected)
        self.paste_stub()
        item = self.snip("add", "--stdin", stdin="ready to paste\r\n")
        self.snip("paste", "--id", item["id"], "--copy-only")
        self.assertEqual((self.root / "paste-bytes").read_bytes(), b"ready to paste")

    def test_capture_notification_is_opt_in_and_optional(self):
        self.snip("add", "--stdin", "--notify", stdin="No notifier")
        self.executable("notify-send", '''printf '%s\\n' "$@" > "$HOME/notification"
exit 1''')
        notice = self.root / "notification"
        self.snip("add", "--stdin", stdin="Quiet")
        self.assertFalse(notice.exists())
        item = self.snip("add", "--stdin", "--notify", "--title", "Example", stdin="Private body")
        self.assertEqual(item["title"], "Example")
        self.assertEqual(notice.read_text().splitlines(), ["-a", "Snip", "Snip saved a snippet", "Example"])

    def test_legacy_json_restores_text_and_skips_absolute_image_paths(self):
        first = self.snip("add", "--stdin", "--category", "Examples", "--title", "Café", stdin="\nbody\r\n\n\n")
        self.snip("used", first["id"])
        self.snip("add", "--stdin", stdin="Uncategorized")
        self.snip("add", "--stdin", stdin="Another pinned item")
        self.snip("create-category", "Empty")
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db, db:
            db.execute("UPDATE items SET updated_at = '2026-01-01 00:00:00' WHERE pinned = 1")
        self.write_image()
        digest = self.ref()
        image = self.snip("save-inbox-new", "--ref", digest, "Screenshots")
        saved = next(item for item in self.snip("snapshot")["items"] if item["id"] == image["id"])
        exported = self.snip("export", "--skip-images")
        legacy_image = self.image_record(saved["path"], contentHash=digest, categoryId=image["categoryId"])
        output, _ = self.write_bundle(*exported["items"], legacy_image, categories=exported["categories"])
        existing = self.run_snip("import", output)
        self.assertEqual(existing.returncode, 0, existing.stderr)
        self.assertEqual(json.loads(existing.stdout), {"imported": 0, "skipped": 4})
        self.assertEqual(existing.stderr, "")

        self.env["SNIP_DATA_DIR"] = str(self.root / "restored")
        result = self.run_snip("import", output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 3, "skipped": 1})
        self.assertEqual(result.stderr.splitlines(), ["Skipped 1 image item(s): 1 outside the export's images folder"])
        restored = self.snip("export")
        self.assertEqual([tab["name"] for tab in restored["categories"]], ["Examples", "Empty", "Screenshots"])
        expected = exported["items"]
        for item in restored["items"] + expected:
            item.pop("id")
        self.assertEqual(restored["items"], expected)
        self.assertFalse((Path(self.env["SNIP_DATA_DIR"]) / "images").exists())

    def test_sidecar_import_copies_managed_image_and_mixes_text_and_rejections(self):
        digest = "ab" * 32
        bundle, sidecar = self.write_bundle(
            {"title": "A note", "body": "Saved text"},
            self.image_record("photo.jpg", contentHash=digest, mime="image/jpeg", categoryId=7),
            self.image_record("renamed.png", categoryId=7),
            categories=[{"id": 7, "name": "Shots"}],
        )
        sidecar.mkdir()
        source = sidecar / "photo.jpg"
        source.write_bytes(PNG)
        (sidecar / "renamed.png").write_text("not an image")
        result = self.run_snip("import", bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 2, "skipped": 1})
        self.assertEqual(result.stderr.splitlines(), ["Skipped 1 image item(s): 1 not a supported image"])
        text, image = self.snip("snapshot")["items"]
        self.assertEqual((text["body"], image["categoryName"]), ("Saved text", "Shots"))
        self.assertFalse(image["imageMissing"])
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db:
            row = db.execute("SELECT content_hash, mime, path FROM items WHERE kind = 'image'").fetchone()
        self.assertEqual(row[:2], (digest, "image/png"))
        owned = Path(row[2])
        self.assertEqual(owned, Path(self.env["SNIP_DATA_DIR"]) / "images" / f"{digest}.png")
        source.write_bytes(OTHER_PNG)
        self.assertEqual(owned.read_bytes(), PNG)
        source.unlink()
        result = self.run_snip("import", bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 0, "skipped": 3})
        self.assertEqual(result.stderr.splitlines(), ["Skipped 1 image item(s): 1 not a supported image"])
        self.assertEqual(list(owned.parent.iterdir()), [owned])

    def test_sidecar_import_rejects_uppercase_hash_of_saved_image(self):
        self.write_image()
        digest = self.ref()
        self.snip("pin-inbox", "--ref", digest)
        before = self.snip("snapshot")["items"]
        bundle, sidecar = self.write_bundle(self.image_record("good.png", contentHash=digest.upper()))
        sidecar.mkdir()
        (sidecar / "good.png").write_bytes(PNG)
        result = self.run_snip("import", bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 0, "skipped": 1})
        self.assertEqual(result.stderr.splitlines(), ["Skipped 1 image item(s): 1 invalid image content hash"])
        self.assertEqual(self.snip("snapshot")["items"], before)
        owned = Path(before[0]["path"])
        self.assertEqual(list(owned.parent.iterdir()), [owned])
        self.assertEqual(owned.read_bytes(), PNG)

    def test_sidecar_import_skips_invalid_paths_and_hashes(self):
        outside = self.root / "outside.png"
        outside.write_bytes(PNG)
        invalid_paths = ("", None, 7, [], str(outside), "../outside.png", "sub/x.png", r"sub\x.png",
                         "nul\0.png", ".", "..", ".hidden.png", "x" * 256, "é" * 128, "\ud800.png")
        no_path = self.image_record("no-path.png")
        no_path.pop("path")
        no_hash = self.image_record("no-hash.png")
        no_hash.pop("contentHash")
        invalid_hashes = (None, 123, "g" * 64, "a" * 63, "a" * 65)
        bundle, sidecar = self.write_bundle(
            *(self.image_record(path) for path in invalid_paths), no_path, no_hash,
            *(self.image_record("valid.png", contentHash=digest) for digest in invalid_hashes),
        )
        sidecar.mkdir()
        (sidecar / "valid.png").write_bytes(PNG)
        (sidecar / ".hidden.png").write_bytes(PNG)
        (sidecar / "sub").mkdir()
        (sidecar / "sub" / "x.png").write_bytes(PNG)
        (sidecar / r"sub\x.png").write_bytes(PNG)
        (sidecar / "no-hash.png").write_bytes(PNG)
        path_count, hash_count = len(invalid_paths) + 1, len(invalid_hashes) + 1
        result = self.run_snip("import", bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 0, "skipped": path_count + hash_count})
        self.assertEqual(result.stderr.splitlines(), [f"Skipped {path_count + hash_count} image item(s): "
                         f"{path_count} outside the export's images folder, {hash_count} invalid image content hash"])
        self.assertEqual(self.snip("snapshot")["items"], [])
        self.assertFalse((Path(self.env["SNIP_DATA_DIR"]) / "images").exists())

    def test_sidecar_import_skips_unsafe_files(self):
        names = ("missing.png", "link.png", "hard.png", "fifo.png", "folder.png", "text.png", "huge.png")
        bundle, sidecar = self.write_bundle(*(self.image_record(name) for name in names))
        outside = self.root / "outside.png"
        outside.write_bytes(PNG)
        sidecar.mkdir()
        (sidecar / "link.png").symlink_to(outside)
        (sidecar / "hard.png").hardlink_to(outside)
        os.mkfifo(sidecar / "fifo.png")
        (sidecar / "folder.png").mkdir()
        (sidecar / "text.png").write_text("not an image")
        with (sidecar / "huge.png").open("wb") as file:
            file.write(PNG)
            file.truncate(64 * 1024 * 1024 + 1)
        result = self.run_snip("import", bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"imported": 0, "skipped": len(names)})
        self.assertEqual(result.stderr.splitlines(), ["Skipped 7 image item(s): 1 image file missing, "
                         "1 image file is a symlink, 1 image file must have exactly one hard link, "
                         "2 not a regular file, 1 not a supported image, 1 image exceeds the 64 MiB size limit"])
        self.assertEqual(self.snip("snapshot")["items"], [])
        self.assertFalse((Path(self.env["SNIP_DATA_DIR"]) / "images").exists())

    def test_sidecar_import_requires_real_sidecar_directory(self):
        bundle, sidecar = self.write_bundle(self.image_record("good.png"))
        # Neither a same-directory attachment nor a symlink to a valid directory counts.
        (self.root / "good.png").write_bytes(PNG)
        real = self.root / "real-sidecar"
        real.mkdir()
        (real / "good.png").write_bytes(PNG)
        for case in ("missing", "symlink", "file"):
            with self.subTest(case=case):
                if case == "symlink":
                    sidecar.symlink_to(real, target_is_directory=True)
                elif case == "file":
                    sidecar.write_bytes(PNG)
                result = self.run_snip("import", bundle)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"imported": 0, "skipped": 1})
                self.assertEqual(result.stderr.splitlines(),
                                 ["Skipped 1 image item(s): 1 export's images folder is missing or not a real directory"])
                self.assertEqual(self.snip("snapshot")["items"], [])
                self.assertFalse((Path(self.env["SNIP_DATA_DIR"]) / "images").exists())
                sidecar.unlink(missing_ok=True)

    def test_sidecar_import_copies_the_open_file_even_if_its_name_changes(self):
        bundle, sidecar = self.write_bundle(self.image_record("good.png"))
        sidecar.mkdir()
        source = sidecar / "good.png"
        source.write_bytes(PNG)
        with patch.dict(os.environ, self.env):
            backend = runpy.run_path(str(SNIP))
        original_fstat = os.fstat

        def swap_after_check(fd):
            info = original_fstat(fd)
            if source.exists() and info.st_ino == source.stat().st_ino and info.st_dev == source.stat().st_dev:
                source.rename(sidecar / "old.png")
                source.write_bytes(OTHER_PNG)
            return info

        with closing(backend["connect"]()) as db, patch("os.fstat", side_effect=swap_after_check):
            self.assertEqual(backend["import_library"](db, bundle), {"imported": 1, "skipped": 0})
            (owned,) = (Path(self.env["SNIP_DATA_DIR"]) / "images").iterdir()
        self.assertEqual(source.read_bytes(), OTHER_PNG)
        self.assertEqual(owned.read_bytes(), PNG)

    def test_import_abort_cleans_new_images_and_rolls_back_database(self):
        self.write_image()
        saved = self.snip("pin-inbox", "--ref", self.ref())["id"]
        old_item = self.snip("snapshot")["items"][0]
        existing = Path(old_item["path"])
        records = [self.image_record(name, categoryId=7) for name in ("first.png", "second.png")]
        bundle, sidecar = self.write_bundle(
            {"title": "A note", "body": "New text"}, *records, categories=[{"id": 7, "name": "Shots"}],
        )
        sidecar.mkdir()
        for record in records:
            (sidecar / record["path"]).write_bytes(OTHER_PNG)
        first = existing.parent / f"{records[0]['contentHash']}.png"
        second = existing.parent / f"{records[1]['contentHash']}.png"
        with patch.dict(os.environ, self.env):
            backend = runpy.run_path(str(SNIP))
        replace = Path.replace

        def fail_second(path, target):
            if target == second:
                self.assertEqual(first.read_bytes(), OTHER_PNG)
                raise OSError(error_code, os.strerror(error_code))
            return replace(path, target)

        for error_code in (errno.ENOSPC, errno.EACCES):
            with self.subTest(error_code=error_code), closing(backend["connect"]()) as db:
                stderr = io.StringIO()
                with (patch.object(Path, "replace", fail_second), redirect_stderr(stderr),
                      self.assertRaises(OSError) as error):
                    backend["import_library"](db, bundle)
                self.assertEqual(error.exception.errno, error_code)
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(list(existing.parent.iterdir()), [existing])
                self.assertEqual(existing.read_bytes(), PNG)
                self.assertEqual(db.execute("SELECT id FROM items").fetchone()[0], saved)
                self.assertEqual(backend["snapshot"](db)["items"], [old_item])
                self.assertEqual(backend["library_categories"](db), [])

    def test_json_round_trip_restores_moved_backup_without_original_library(self):
        first = self.add_text("Café\nbody\r\n\n", "Notes", pinned=True)
        second = self.add_text("Second note", "Notes", pinned=True)
        self.snip("swap-order", first["id"], second["id"])
        self.snip("used", first["id"])
        self.add_text("Another note", "Notes")
        self.snip("create-category", "Empty")
        source = self.write_image()
        ref = self.ref()
        self.snip("save-inbox-new", "--ref", ref, "Shots")
        original_order = self.tab_orders()
        old_library = Path(self.env["SNIP_DATA_DIR"])
        original = self.root / "original"
        original.mkdir()
        backup = original / "backup.json"
        result = self.run_snip("export", "--output", backup)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        exported = json.loads(backup.read_text())
        self.assertEqual((exported["format"], exported["version"]), ("snip", 1))
        (attachment,) = [item for item in exported["items"] if item["kind"] == "image"]
        name = hashlib.sha256(PNG).hexdigest() + ".png"
        self.assertEqual((attachment["path"], attachment["mime"], attachment["contentHash"]), (name, "image/png", ref))
        sidecar = original / "backup.json.images"
        self.assertEqual(list(sidecar.iterdir()), [sidecar / name])
        self.assertEqual((sidecar / name).read_bytes(), PNG)

        moved = original.rename(self.root / "moved")
        source.unlink()
        shutil.rmtree(old_library)
        self.env["SNIP_DATA_DIR"] = str(self.root / "restored")
        result = self.run_snip("import", moved / backup.name)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout), {"imported": 4, "skipped": 0})
        restored = self.snip("snapshot")
        self.assertEqual(self.tab_orders(restored), original_order)
        (image,) = [item for item in restored["items"] if item["kind"] == "image"]
        self.assertFalse(image["imageMissing"])
        self.assertEqual(Path(image["path"]).read_bytes(), PNG)
        copy = self.root / "restored.json"
        result = self.run_snip("export", "--output", copy)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        restored_export = json.loads(copy.read_text())
        for data in (exported, restored_export):
            names = {cat["id"]: cat["name"] for cat in data["categories"]}
            data["categories"] = list(names.values())
            for item in data["items"]:
                item.pop("id")
                item["categoryId"] = names.get(item["categoryId"])
        self.assertEqual(restored_export, exported)

    def test_json_export_text_only_modes_do_not_create_sidecars(self):
        self.add_text("A note", "Notes")
        expected = self.snip("export")
        backup = self.root / "text.json"
        sidecar = self.root / "text.json.images"
        text_only = self.run_snip("export", "--output", backup)
        self.assertEqual((text_only.returncode, text_only.stderr), (0, ""))
        self.assertEqual(json.loads(backup.read_text()), expected)
        self.assertFalse(sidecar.exists())
        self.write_image()
        self.snip("pin-inbox", "--ref", self.ref())
        stdout = self.run_snip("export")
        self.assertEqual(stdout.returncode, 0, stdout.stderr)
        self.assertEqual(stdout.stderr.splitlines(), ["Skipped 1 image item(s); use --output to include images"])
        self.assertEqual(json.loads(stdout.stdout), expected)
        skip = self.run_snip("export", "--output", backup, "--skip-images")
        self.assertEqual(skip.returncode, 0, skip.stderr)
        self.assertEqual(skip.stderr.splitlines(), ["Skipped 1 image item(s)"])
        self.assertEqual(json.loads(backup.read_text()), expected)
        self.assertFalse(sidecar.exists())

    def test_json_export_skips_unmanaged_missing_and_unsupported_images(self):
        source = self.write_image()
        saved = self.snip("pin-inbox", "--ref", self.ref())["id"]
        (item,) = self.snip("snapshot")["items"]
        owned = Path(item["path"])
        legacy = owned.rename(owned.with_suffix(".jpg"))
        missing = owned.parent / "missing.png"
        linked = owned.parent / "link.png"
        bad = owned.parent / "bad.png"
        huge = owned.parent / "huge.png"
        linked.symlink_to(source)
        bad.write_text("not an image")
        with huge.open("wb") as file:
            file.write(PNG)
            file.truncate(64 * 1024 * 1024 + 1)
        with closing(sqlite3.connect(Path(self.env["SNIP_DATA_DIR"]) / "snip.db")) as db, db:
            db.execute("UPDATE items SET path = ?, mime = 'image/jpeg' WHERE id = ?", (str(legacy), saved))
            for index, path in enumerate((source, missing, linked, bad, huge)):
                db.execute("INSERT INTO items(kind, title, path, mime, content_hash, position) "
                           "VALUES ('image', 'Skipped', ?, 'image/png', ?, ?)", (str(path), str(index), index))
        backup = self.root / "backup.json"
        result = self.run_snip("export", "--output", backup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.splitlines(), ["Skipped 5 image item(s)"])
        (image,) = json.loads(backup.read_text())["items"]
        self.assertEqual((image["id"], image["mime"], image["path"]),
                         (saved, "image/png", hashlib.sha256(PNG).hexdigest() + ".png"))
        sidecar = self.root / "backup.json.images"
        self.assertEqual(list(sidecar.iterdir()), [sidecar / image["path"]])
        self.assertEqual((sidecar / image["path"]).read_bytes(), PNG)
        legacy.unlink()
        all_skipped = self.root / "all-skipped.json"
        result = self.run_snip("export", "--output", all_skipped)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.splitlines(), ["Skipped 6 image item(s)"])
        self.assertEqual(json.loads(all_skipped.read_text())["items"], [])
        self.assertFalse((self.root / "all-skipped.json.images").exists())

    def test_json_export_reuses_same_bytes_and_leaves_old_attachments(self):
        self.write_image()
        ref = self.ref()
        self.snip("pin-inbox", "--ref", ref)
        self.write_image(filename="duplicate-bytes.png")
        duplicate = self.snip("pin-inbox", "--ref", self.ref())["id"]
        backup = self.root / "backup.json"
        sidecar = self.root / "backup.json.images"
        sidecar.mkdir()
        name = hashlib.sha256(PNG).hexdigest() + ".png"
        attachment = sidecar / name
        attachment.write_bytes(PNG)
        original = attachment.stat()
        result = self.run_snip("export", "--output", backup)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual([item["path"] for item in json.loads(backup.read_text())["items"]], [name, name])
        self.assertEqual(list(sidecar.iterdir()), [attachment])
        self.snip("delete", duplicate)
        self.write_image(OTHER_PNG)
        self.snip("pin-inbox", "--ref", ref)
        with backup.open("rb") as previous:
            old_json = backup.read_bytes()
            result = self.run_snip("export", "--output", backup)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(previous.read(), old_json)
        updated = hashlib.sha256(OTHER_PNG).hexdigest() + ".png"
        self.assertEqual([item["path"] for item in json.loads(backup.read_text())["items"]], [updated])
        self.assertEqual({file.name for file in sidecar.iterdir()}, {name, updated})
        self.assertEqual((sidecar / updated).read_bytes(), OTHER_PNG)
        self.assertEqual(attachment.read_bytes(), PNG)
        self.assertEqual((attachment.stat().st_ino, attachment.stat().st_mtime_ns), (original.st_ino, original.st_mtime_ns))

    def test_json_export_refuses_unsafe_sidecar_without_writing(self):
        self.write_image()
        self.snip("pin-inbox", "--ref", self.ref())
        backup = self.root / "backup.json"
        backup.write_bytes(b"original JSON")
        sidecar = self.root / "backup.json.images"
        other = self.root / "elsewhere"
        other.mkdir()
        for case in ("symlink", "file"):
            with self.subTest(case=case):
                if case == "symlink":
                    sidecar.symlink_to(other, target_is_directory=True)
                else:
                    sidecar.write_bytes(b"not a directory")
                error = self.snip("export", "--output", backup, success=False)
                self.assertIn("Export's images folder must be a directory, not a symlink or file", error)
                self.assertEqual(backup.read_bytes(), b"original JSON")
                self.assertEqual(list(other.iterdir()), [])
                sidecar.unlink()

        sidecar.mkdir()
        target = other / "target.png"
        target.write_bytes(OTHER_PNG)
        attachment = sidecar / (hashlib.sha256(PNG).hexdigest() + ".png")
        attachment.symlink_to(target)
        error = self.snip("export", "--output", backup, success=False)
        self.assertIn("Export's images folder contains a symlink", error)
        self.assertTrue(attachment.is_symlink())
        self.assertEqual(target.read_bytes(), OTHER_PNG)
        attachment.unlink()
        attachment.write_bytes(OTHER_PNG)
        error = self.snip("export", "--output", backup, success=False)
        self.assertIn("Existing export attachment does not match its name", error)
        self.assertEqual(attachment.read_bytes(), OTHER_PNG)
        self.assertEqual(backup.read_bytes(), b"original JSON")
        self.assertEqual(list(sidecar.iterdir()), [attachment])

    def test_json_export_replaces_output_symlink_without_following_it(self):
        self.add_text("A note")
        other = self.root / "elsewhere.json"
        other.write_bytes(b"untouched")
        backup = self.root / "backup.json"
        backup.symlink_to(other)
        result = self.run_snip("export", "--output", backup)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertFalse(backup.is_symlink())
        self.assertEqual(json.loads(backup.read_text())["items"][0]["body"], "A note")
        self.assertEqual(other.read_bytes(), b"untouched")

    def test_json_export_publishes_json_last_and_leaves_previous_file_on_failure(self):
        self.write_image()
        self.snip("pin-inbox", "--ref", self.ref())
        backup = self.root / "backup.json"
        previous = b'{"format":"snip","version":1,"categories":[],"items":[]}\n'
        backup.write_bytes(previous)
        sidecar = self.root / "backup.json.images"
        attachment = sidecar / (hashlib.sha256(PNG).hexdigest() + ".png")
        with patch.dict(os.environ, self.env):
            backend = runpy.run_path(str(SNIP))
        replace = os.replace

        def fail_json_rename(source, target, **kwargs):
            if target == backup.name:
                self.assertEqual(backup.read_bytes(), previous)
                self.assertEqual(attachment.read_bytes(), PNG)
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return replace(source, target, **kwargs)

        with closing(backend["connect"]()) as db, patch("os.replace", side_effect=fail_json_rename):
            with self.assertRaises(OSError) as error:
                backend["write_json_backup"]([], backend["library_items"](db), backup, False)
        self.assertEqual(error.exception.errno, errno.ENOSPC)
        self.assertEqual(backup.read_bytes(), previous)
        self.assertEqual(list(sidecar.iterdir()), [attachment])
        self.assertEqual(list(self.root.glob(".snip-*.tmp")), [])

    def test_json_export_refuses_markdown_filename_and_help_explains_backups(self):
        for name in ("backup.md", "backup.MD", ".md"):
            with self.subTest(name=name):
                target = self.root / name
                error = self.snip("export", "--format", "json", "--output", target, success=False)
                self.assertIn("JSON export cannot use a .md filename", error)
                self.assertFalse(target.exists())
        help_text = " ".join(self.run_snip("export", "--help").stdout.split())
        for phrase in ("Standard output and Markdown are text-only", "backup.json.images/", "Old files in that folder are kept",
                       "Restore into a fresh library", "even if their image file is missing", "1.1 and earlier restore text only",
                       "re-export from the original library"):
            self.assertIn(phrase, help_text)

    def test_json_preserves_swapped_order_and_prepends_only_new_items(self):
        first = self.add_text("A", "Work", pinned=True)
        self.add_text("B", "Other", pinned=True)
        second = self.add_text("C", "Work", pinned=True)
        third = self.add_text("D", "Work")
        fourth = self.add_text("E", "Work")
        self.snip("swap-order", first["id"], second["id"])
        self.snip("swap-order", third["id"], fourth["id"])
        source = self.root / "ordered.json"
        result = self.run_snip("export", "--output", source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([item["title"] for item in json.loads(source.read_text())["items"]], list("ABCDE"))
        expected = self.tab_orders()

        self.env["SNIP_DATA_DIR"] = str(self.root / "empty")
        self.assertEqual(self.snip("import", source), {"imported": 5, "skipped": 0})
        self.assertEqual(self.tab_orders(), expected)

        self.env["SNIP_DATA_DIR"] = str(self.root / "existing")
        self.add_text("A", "Other", pinned=True)
        self.add_text("Keep pinned", "Work", pinned=True)
        self.add_text("D", "Work")
        self.add_text("Keep unpinned", "Work")
        self.assertEqual(self.snip("import", source), {"imported": 3, "skipped": 2})
        self.assertEqual(self.tab_orders(), {
            None: ["B", "C", "Keep pinned", "A"],
            "Work": ["C", "Keep pinned", "E", "Keep unpinned", "D"], "Other": ["B", "A"],
        })

    def test_markdown_round_trip_preserves_verbatim_bodies(self):
        examples = ["Short text", "\n## Nested heading\n```\ntext in code\n```\n\n",
                    "\nonly a leading newline and CRLF\r\n  ", "```unclosed\nplain text", "## Heading at start"]
        example_ids = []
        for index, body in enumerate(examples):
            item = self.snip("add", "--stdin", "--category", "Café notes", "--title", f"Example {index}", stdin=body + "\n")
            example_ids.append(item["id"])
        self.snip("swap-order", example_ids[0], example_ids[2])
        self.snip("toggle-pin", example_ids[1])
        example_order = ["Example 1", "Example 4", "Example 3", "Example 0", "Example 2"]
        self.snip("add", "--stdin", "--category", "Pinned", "--title", "Categorized", stdin="named Pinned")
        title = "Separator & &#10;\r\nSecond line"
        self.snip("add", "--stdin", "--category", "A/B%20", "--title", title, stdin="category path")
        self.snip("add", "--stdin", "--title", "Uncategorized", stdin="pinned note")
        self.snip("pin-inbox", "--ref", self.ref())
        self.write_image()
        self.snip("pin-inbox", "--ref", self.ref())
        directory = self.root / "markdown"
        self.assertIn("requires --output DIR", self.snip("export", "--format", "markdown", success=False))
        result = self.run_snip("export", "--format", "markdown", "--output", directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({file.name for file in directory.iterdir()},
                         {"Café notes.md", "%50inned.md", "A%2FB%2520.md", "Pinned.md"})
        md = (directory / "Café notes.md").read_bytes().decode("utf-8")
        self.assertEqual([line[3:] for line in md.splitlines() if line.startswith("## Example ")], example_order)
        self.assertIn("## Example 0\nShort text\n\n", md)
        self.assertIn("````snip\n" + examples[1] + "\n````", md)
        self.assertNotIn("Screenshot", (directory / "Pinned.md").read_text())

        self.env["SNIP_DATA_DIR"] = str(self.root / "restored")
        self.assertEqual(self.snip("import", directory), {"imported": 9, "skipped": 0})
        self.assertEqual(self.snip("import", directory), {"imported": 0, "skipped": 9})
        restored = self.snip("snapshot")
        self.assertEqual(self.tab_orders(restored)["Café notes"], example_order)
        saved = {item["title"]: item for item in restored["items"]}
        self.assertFalse(saved["Example 1"]["pinned"])
        for index, body in enumerate(examples):
            item = saved[f"Example {index}"]
            self.assertEqual(item["body"], body)
            self.assertEqual(item["categoryName"], "Café notes")
        self.assertEqual(saved["Categorized"]["categoryName"], "Pinned")
        self.assertEqual(saved[title]["categoryName"], "A/B%20")
        self.assertIsNone(saved["Uncategorized"]["categoryId"])
        self.assertTrue(saved["Uncategorized"]["pinned"])

    def test_markdown_import_skips_symlinks_and_nonregular_entries(self):
        directory = self.root / "markdown"
        directory.mkdir()
        (directory / "Keep.md").write_text("## Kept\nUseful text\n")
        outside = self.root / "Elsewhere.md"
        outside.write_text("## Ignored\nOutside text\n")
        (directory / "Link.md").symlink_to(outside)
        (directory / "Folder.md").mkdir()
        fifo = directory / "Pipe.md"
        os.mkfifo(fifo)
        self.assertEqual(self.snip("import", directory), {"imported": 1, "skipped": 0})
        snapshot = self.snip("snapshot")
        self.assertEqual([item["body"] for item in snapshot["items"]], ["Useful text"])
        self.assertEqual([tab["name"] for tab in snapshot["categories"]], ["Keep"])
        self.assertEqual(self.snip("import", fifo, success=False).splitlines(),
                         ["snip: Markdown import requires a regular file"])

    def test_import_single_markdown_and_reject_invalid_json(self):
        source = self.root / "Shell.md"
        self.add_text("Existing", "Shell")
        source.write_text("## Script\n```sh\n## Not a new item\n```\n\n## Another\nhi\n")
        self.assertEqual(self.snip("import", source), {"imported": 2, "skipped": 0})
        items = self.snip("snapshot")["items"]
        self.assertEqual({item["categoryName"] for item in items}, {"Shell"})
        self.assertEqual([(item["title"], item["body"]) for item in items],
                         [("Script", "```sh\n## Not a new item\n```"), ("Another", "hi"), ("Existing", "Existing")])
        broken = self.root / "invalid.json"
        broken.write_text('{"format":"snip","version":2,"categories":[],"items":[]}')
        self.assertIn("Expected a Snip JSON export", self.snip("import", broken, success=False))
        self.assertEqual(self.snip("snapshot")["items"], items)

    def test_numeric_new_tab_name_is_a_name_not_an_id(self):
        first = self.snip("create-category", "Alpha")["id"]
        self.write_history("numeric tab")
        ref = self.snip("snapshot")["inbox"][0]["ref"]
        created = self.snip("save-inbox-new", "--ref", ref, str(first))["categoryId"]
        self.assertNotEqual(created, first)
        snapshot = self.snip("snapshot")
        self.assertEqual({c["id"]: c["name"] for c in snapshot["categories"]}[created], str(first))
        self.assertEqual(snapshot["items"][0]["categoryId"], created)

    def test_subtitles_skip_the_title_and_describe_images(self):
        self.write_history("Heading\n\nSecond line", "one line only")
        inbox = self.snip("snapshot")["inbox"]
        self.assertEqual([entry["subtitle"] for entry in inbox], ["Second line", "1 line · 13 chars"])
        self.snip("pin-inbox", "--ref", inbox[0]["ref"])
        self.assertEqual(self.snip("snapshot")["items"][0]["subtitle"], "Second line")
        source = self.root / "pixel.png"
        source.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + (3).to_bytes(4, "big") + (2).to_bytes(4, "big"))
        self.history.write_text(json.dumps([{"type": "image", "path": str(source), "mime": "image/png"}]))
        self.assertEqual(self.snip("snapshot")["inbox"][0]["subtitle"], "PNG · 3×2 · 0 KB")
        source.unlink()
        self.assertEqual(self.snip("snapshot")["inbox"][0]["subtitle"], "PNG · file missing")

    def test_top_level_help_lists_only_public_commands(self):
        result = self.run_snip("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        public = {"add", "paste", "edit", "export", "import", "doctor", "config"}
        internal = ("snapshot", "pin-inbox", "save-inbox", "save-inbox-new", "toggle-pin", "delete",
                    "delete-category", "create-category", "used", "swap-order")
        listed = {line.split()[0] for line in result.stdout.partition("commands:\n")[2].splitlines()
                  if line.startswith("    ")}
        self.assertEqual(listed, public)
        for command in internal:
            self.assertNotIn(command, result.stdout)
        self.assertNotIn("==SUPPRESS==", result.stdout)
        self.assertEqual(self.run_snip("snapshot").returncode, 0)

    def test_default_cli_uses_public_plugin_id(self):
        self.executable("omarchy-shell", r'''printf '"%s %s %s %s"\n' "$1" "$2" "$3" "$4"''')
        self.assertEqual(self.snip(), "shell toggle themaxcoder.snip {}")


if __name__ == "__main__":
    unittest.main()
