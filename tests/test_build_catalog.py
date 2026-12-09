import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_catalog as bc  # noqa: E402


def load_catalog() -> dict:
    return json.loads(bc.CATALOG.read_text(encoding="utf-8"))


class RepoState(unittest.TestCase):
    def test_catalog_is_valid(self):
        self.assertEqual(bc.validate(load_catalog()), [])

    def test_generated_files_are_up_to_date(self):
        self.assertEqual(bc.main(["--check"]), 0)


class Marketplace(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog()
        self.market = bc.build_marketplace(self.catalog)
        self.by_name = {p["name"]: p for p in self.market["plugins"]}

    def test_bundle_depends_on_every_bundled_plugin(self):
        bundle = self.by_name[self.catalog["bundle"]["name"]]
        expected = [p["name"] for p in self.catalog["plugins"] if bc.is_bundled(p)]
        self.assertEqual(bundle["dependencies"], expected)

    def test_every_catalog_plugin_is_listed(self):
        for p in self.catalog["plugins"]:
            self.assertIn(p["name"], self.by_name)

    def test_local_plugins_are_rooted_at_their_skill_folder(self):
        # Rooting at the repo would pull in every sibling under skills/.
        for p in self.catalog["plugins"]:
            if p["repo"] is None:
                entry = self.by_name[p["name"]]
                self.assertEqual(entry["source"], "./" + p["skills"][0])
                self.assertEqual(entry["skills"], ["./"])

    def test_remote_plugins_use_github_sources(self):
        for p in self.catalog["plugins"]:
            if p["repo"] is not None:
                entry = self.by_name[p["name"]]
                self.assertEqual(entry["source"], {"source": "github", "repo": p["repo"]})


class Validation(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog()

    def errors_for(self, mutate, root=bc.ROOT):
        cat = copy.deepcopy(self.catalog)
        mutate(cat)
        return bc.validate(cat, root)

    def test_duplicate_names_rejected(self):
        errs = self.errors_for(lambda c: c["plugins"].append(copy.deepcopy(c["plugins"][0])))
        self.assertTrue(any("duplicate" in e for e in errs))

    def test_bundle_name_collision_rejected(self):
        def mutate(c):
            c["plugins"][0]["name"] = c["bundle"]["name"]
        self.assertTrue(any("collides" in e for e in self.errors_for(mutate)))

    def test_unknown_category_rejected(self):
        def mutate(c):
            c["plugins"][0]["category"] = "nope"
        self.assertTrue(any("unknown category" in e for e in self.errors_for(mutate)))

    def test_missing_local_skill_rejected(self):
        def mutate(c):
            c["plugins"].append(
                {**c["plugins"][-1], "name": "ghost", "skills": ["skills/ghost"]}
            )
        self.assertTrue(any("does not exist" in e for e in self.errors_for(mutate)))

    def test_frontmatter_name_must_match_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "skills" / "real-name"
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("---\nname: other-name\ndescription: x\n---\n")

            def mutate(c):
                c["plugins"] = [
                    {**c["plugins"][-1], "name": "real-name", "skills": ["skills/real-name"]}
                ]
            errs = self.errors_for(mutate, Path(tmp))
            self.assertTrue(any("expected 'real-name'" in e for e in errs))

    def test_path_escape_rejected(self):
        def mutate(c):
            c["plugins"][0]["skills"] = ["../outside"]
        self.assertTrue(any("inside the repo" in e for e in self.errors_for(mutate)))


class ReadmeSection(unittest.TestCase):
    def test_missing_markers_raise(self):
        with self.assertRaises(bc.CatalogError):
            bc.render_readme(load_catalog(), "# no markers here\n")

    def test_install_commands_use_marketplace_repo(self):
        cat = load_catalog()
        section = bc.build_readme_section(cat)
        for p in cat["plugins"]:
            self.assertIn(f"--marketplace {cat['marketplace']['repo']}", section)
            self.assertIn(f"`{p['name']}`", section)


class Site(unittest.TestCase):
    def test_site_lists_everything_and_escapes(self):
        cat = load_catalog()
        cat["plugins"][0]["tagline"] = "<script>"
        page = bc.render_site(cat)
        self.assertNotIn("<script>", page)
        self.assertIn("/plugin install astack", page)
        for p in cat["plugins"]:
            self.assertIn(p["name"], page)



class OtherAgents(unittest.TestCase):
    def setUp(self):
        self.catalog = load_catalog()
        self.by_name = {p["name"]: p for p in self.catalog["plugins"]}

    def plugin(self, **overrides):
        p = copy.deepcopy(self.catalog["plugins"][0])
        p.update(overrides)
        return p

    def test_local_plugin_installs_its_skill_from_this_repo(self):
        p = self.plugin(repo=None, skills=["skills/judgment-coach"])
        self.assertEqual(
            bc.npx_cmd(self.catalog, p),
            f"npx skills add {self.catalog['marketplace']['repo']} --skill judgment-coach",
        )

    def test_local_plugin_uses_folder_name_not_plugin_name(self):
        # frontend-engineering ships the claude-code-frontend-design skill.
        p = self.plugin(name="frontend-engineering", repo=None,
                        skills=["skills/claude-code-frontend-design"])
        self.assertTrue(bc.npx_cmd(self.catalog, p).endswith("--skill claude-code-frontend-design"))

    def test_remote_plugin_installs_from_its_own_repo(self):
        p = self.plugin(repo="someone/thing", skills=["a", "b"])
        self.assertEqual(bc.npx_cmd(self.catalog, p), "npx skills add someone/thing")

    def test_install_script_covers_every_non_claude_only_plugin(self):
        script = bc.install_script(self.catalog)
        self.assertTrue(script.startswith("#!/bin/sh\n"))
        self.assertIn("set -eu", script)
        for p in self.catalog["plugins"]:
            line = f'{bc.npx_cmd(self.catalog, p)} "$@"'
            if bc.supports_other_agents(p):
                self.assertIn(line, script)
            else:
                self.assertNotIn(line, script)

    def test_install_script_names_skipped_claude_only_plugins(self):
        catalog = copy.deepcopy(self.catalog)
        catalog["plugins"][0]["agents"] = ["claude-code"]
        script = bc.install_script(catalog)
        self.assertIn(f"Claude Code only, not installed here: {catalog['plugins'][0]['name']}", script)

    def test_readme_rows_show_agents_and_only_relevant_installs(self):
        catalog = copy.deepcopy(self.catalog)
        catalog["plugins"][0]["agents"] = ["claude-code"]
        catalog["plugins"][1]["agents"] = ["codex", "cursor"]
        section = bc.build_readme_section(catalog)
        rows = {r.split("`")[1]: r for r in section.splitlines() if r.startswith("| [`")}
        only_claude, no_claude = rows[catalog["plugins"][0]["name"]], rows[catalog["plugins"][1]["name"]]
        self.assertIn("| Claude Code |", only_claude)
        self.assertNotIn("npx skills", only_claude)
        self.assertIn("| Codex, Cursor |", no_claude)
        self.assertNotIn("/plugin install", no_claude)
        self.assertIn("npx skills add", no_claude)


class Bundling(unittest.TestCase):
    """Plugins with "bundled": false are listed and installable, but the
    astack bundle and install.sh leave them out."""

    def setUp(self):
        self.catalog = copy.deepcopy(load_catalog())
        self.standalone = self.catalog["plugins"][0]
        self.standalone["bundled"] = False

    def test_bundled_defaults_to_true(self):
        self.assertTrue(bc.is_bundled({"name": "x"}))
        self.assertFalse(bc.is_bundled(self.standalone))

    def test_non_boolean_bundled_rejected(self):
        self.standalone["bundled"] = "no"
        self.assertTrue(any("bundled must be true or false" in e
                            for e in bc.validate(self.catalog)))

    def test_bundle_dependencies_skip_standalone(self):
        market = bc.build_marketplace(self.catalog)
        by_name = {p["name"]: p for p in market["plugins"]}
        deps = by_name[self.catalog["bundle"]["name"]]["dependencies"]
        self.assertNotIn(self.standalone["name"], deps)
        # Still installable on its own from the marketplace.
        self.assertIn(self.standalone["name"], by_name)

    def test_install_script_skips_standalone_and_names_it(self):
        script = bc.install_script(self.catalog)
        self.assertNotIn(f'{bc.npx_cmd(self.catalog, self.standalone)} "$@"', script)
        self.assertIn(f"Standalone, install on its own: {self.standalone['name']}", script)

    def test_bundle_readme_skips_standalone(self):
        self.assertNotIn(f"`{self.standalone['name']}`", bc.bundle_readme(self.catalog))

    def test_catalog_readme_still_lists_standalone_and_marks_it(self):
        section = bc.build_readme_section(self.catalog)
        row = next(r for r in section.splitlines()
                   if r.startswith(f"| [`{self.standalone['name']}`]"))
        self.assertIn("Not in the `astack` bundle", row)


if __name__ == "__main__":
    unittest.main()
