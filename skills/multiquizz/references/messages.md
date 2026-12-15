# Messages to send

- When a decision calls for a message (replying to someone, asking a question, announcing a choice), offer it at the bottom of the quiz, ready to copy. Personal project or work: Slack, GitHub, Discord, email, the channel does not matter.
- Two moments. A message that depends on no answer goes in the JSON's `messages`, ready as soon as the page opens. A message that depends on the answers is written after the read-back (section 4 of SKILL.md); in that case put `"messages_apres": true` in the JSON so the page announces the spot.
- Fields: `id` (e.g. `M1`), `pour` (person or group), `ou` (#channel, DM, PR #12, email), `pourquoi` (one line), `format`, `texte`, optional `lien` (the thread, the PR).
- `format` depends on the destination: `slack` and `markdown` are both written in ordinary Markdown (`**bold**`, `_italic_`, `~~struck~~`, `` `code` ``, `- ` lists, `[text](url)` links); for `slack`, the page also copies the formatting that Slack pastes as is. `texte`: email, text message, no formatting.
- Message ids unique over the whole round, never reused for another message (after `M3`, the next one is `M4`, even in a republished round).
- On each card, the user can edit, copy, tick "Sent", or set the message aside with an optional reason.
- The tone is the user's, not yours: rely on their memories about tone, their own messages in the conversation and their past edits. Short, direct, no empty phrases, in the recipient's language.
- You never send anything yourself. Slack messages, emails and DMs always stay in the quiz. Only a message that the user's instructions explicitly send to another tool (for example replies to issues and PRs of a repo tracked in a drafting tool) does not go there.

## After the read-back

- Write the messages that follow from their answers: `ArtifactData` `set`, collection `messages`, doc `<tour>`, data `{"liste": [message, ...]}` (same fields and rules as in the JSON). The document is replaced as a whole: put back the ones you had already written and are keeping. A message with the same `id` as a message of the JSON replaces it. No em dash. If `messages_apres` was true and no message turns out to be useful, write `{"liste": [], "aucun": "No message to send: <reason in one line>."}`.
- Their edits and the messages they set aside teach you their tone: compare each `texte` with its `base`, read the `raison`s. If a difference keeps coming back (length, formal or informal address, removed phrases, emojis, punctuation, kind of message set aside), keep it in a feedback memory about their messages (update the existing one). They often edit afterwards: reread `reponses/<tour>.messages` when they come back to you about this quiz.
