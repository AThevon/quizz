# Decision log

A single artifact, shared by all projects, that keeps what has been settled. Its link is in `~/.claude/quizz-registre.json` (`{"url": "https://claude.ai/..."}`), outside the skill and outside the projects: it is the only source, do not store it in a project's memory (each project ended up creating its own).

- File missing: look for "Decision log" with `Artifact` `list` (older ones are titled "Registre des décisions"). Only one found: write its link to the file. Several: keep the one with the most decisions, copy the others into it (one `batch` of `set`, same ids), write the file, and tell the user which ones they can delete. None: publish `${CLAUDE_SKILL_DIR}/decision-log.html` as is (no build), with `capabilities: {"db": {}}` and `icon: "list"`, when the first quiz is applied, write the file and give the link.
- Dead link in the file (artifact deleted): same search, then rewrite the file.

- **Before a quiz**: `ArtifactData` `query` (or `list`) on the log's `decisions` collection, filtered on the project, so as not to ask again what is settled (section 1 of SKILL.md).
- **After applying**: a single `ArtifactData` `batch` on the log's URL, collection `decisions`, one `set` per settled question (choix or multi answered, `toi` that you settled; not the framing, nor the empty ones, nor the hidden ones). Document id: `<project>~<tour>~<qid>` in lowercase (letters, digits, `_ - . ~ : @ +`), e.g. `my-app~t2~q3`. Content, in the person's language:
  ```json
  {"projet": "my-app", "sujet": "Design", "question": "Main button color",
   "decision": "Sky blue for calls to action, green kept for promotions",
   "le": "2026-10-20T14:50:00+02:00", "quiz": "https://claude.ai/code/artifact/...",
   "tour": "t2", "qid": "Q3", "statut": "active", "note": "optional: note or condition"}
  ```
  `projet`: short, stable name (repo or folder), always written the same way, it is the filter key. `decision`: what was applied, in one concrete sentence, never the letter of the option.
- **Replace**: when a decision replaces an older one, `update` the old one with `{"statut": "remplacee", "remplacee_par": "<id of the new one>"}` in the same batch. Never delete a decision.
- Never a person's name, never an em dash. End with one line to the user giving the number of decisions added.
