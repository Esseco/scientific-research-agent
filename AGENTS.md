# Maintaining Scientific Research Agent

Keep shared behavior in [SKILL.md](SKILL.md) and `scripts/`. Keep each user's vault, paths, progress and personal preferences outside this repository. Use synthetic examples for fixes discovered in a private project.

- Run `python -X utf8 -B -m unittest discover -s tests` from this directory. Keep test writes in temporary directories.
- If the user has explicitly linked a personal workspace, follow its maintenance instructions for a read-only check with the same scripts. Check the project index and open one study and one tool overview. Never search for unrelated vaults or import real sessions during a routine test.
- Preserve compatible local settings. When a setting changes, include a migration note. Report which checks ran and any unverified integration.
- Check the publishable file list for private content. Publish only on explicit request.
