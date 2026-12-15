# Changelog

Versions follow [SemVer](https://semver.org/). Details for each version are on the [Releases](https://github.com/AThevon/quizz/releases) page.

## 1.12.0 (2026-12-15)

- The skill's instructions, scripts and messages are now in English. Quizzes are still written in your language, and the page still exists in English and in French.
- The decision log page has an English interface, and a French one when the browser is in French.
- Some files of the skill have a new name: `verifie.py` is `check_visuals.py`, `registre.html` is `decision-log.html`. Quizzes already published, personal themes and the existing decision log keep working as they are.

## 1.11.0 (2026-12-01)

- The skill is now `/multiquizz` (it was `/quizz`), to tell it apart from other quiz skills you may have. In a plugin listing it shows as `quizz:multiquizz`. Everything else stays: themes with `/multiquizz theme`, your `~/.claude/quizz-theme.json` and decision log keep working as they are.

## 1.10.0 (2026-11-26)

- Phone-friendly answering: on a touch screen, every text field uses at least 16 px, so Safari on iPhone no longer zooms the page each time you type a note.
- The field you tap stays visible above the virtual keyboard.
- After "Send my answers", when the page cannot wake Claude (the Claude mobile app may not offer sending to Claude), it now says your answers are saved and to tell Claude "it's sent" in your conversation, from any device, instead of pointing to a terminal.
- If the page cannot save at all (opened outside claude.ai), it says so plainly instead of claiming it was sent.
- The skill reads your answers whatever device you answered from.

## 1.9.0 (2026-11-25)

- Bubble is now the default theme: quizzes of anyone who has not picked a theme, and the decision log. It is the former `homie` theme, renamed, with the same look.
- `ardoise` becomes a choice like the others: `/quizz theme ardoise`, or `{"nom": "Ardoise", "base": "ardoise"}` in `~/.claude/quizz-theme.json`.
- `homie` still works everywhere a theme name does (`--theme`, the quiz's `theme` field, a custom theme's `base`, the preview). A custom theme without a `base` still starts from `ardoise`.
- A personal theme that is broken or names an unknown theme now falls back to Bubble, with the same warning as before.
- The decision log page follows Bubble, light and dark. An already published log keeps its look until it is published again.
- The `?` help and the one-time theme tip name the default theme.

## 1.8.0 (2026-11-21)

- The quiz interface now exists in English: a quiz with `"langue": "en"` gets English buttons, help, overview, summary, Dig in, Reframe, save states, dates and the prompts sent to the in-page Claude. Claude writes the quiz in your language and sets the field when you talk to it in English. Without the field, the page is French and byte for byte the same as before.
- Interface strings live in `skills/quizz/langues/` (one file per language), the template only holds `{{key}}` markers. `build.py` refuses an unknown language with a clear message.
- The theme preview (`build.py --apercu --langue en`) and the one-time theme tip follow the language too.
- README and changelog in English, screenshots retaken from an English quiz.

## 1.7.1 (2026-11-21)

- Reworked README: badges, quiz screenshots, gallery of the five themes, commands as a table.
- This changelog, and a fuller plugin manifest (homepage, keywords).

## 1.7.0 (2026-11-21)

- Themes are discoverable: the page's `?` help reminds the quiz author of `/quizz theme`, and Claude mentions it once, on the first quiz of someone who has no theme yet.

## 1.6.0 (2026-11-21)

- New built-in theme `homie`: the glass bubble of the Homie suite (pastel sky, milky glass, white edges, very rounded, Fredoka and Figtree, small Homie orb).
- Themes accept an optional `matiere` (sky, glass, blur, edge, shapes, orb, radius per level). The four existing themes render identically.

## 1.5.1 (2026-11-18)

- More compact Dig in panel: quick asks on one line, your question and "Ask" side by side.

## 1.5.0 (2026-11-16)

- Solo by default, with others on request.
- Visuals keep their shape (portrait, square, landscape), photo orientation respected.
- `verifie.py`: checks and captures every visual in headless Chrome before publishing.
- A single decision log (`~/.claude/quizz-registre.json`).

Earlier versions have no tag: see the commit history.
