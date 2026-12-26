# W4: messages in the household's language

Branch `feat/german-messages` in this repo. Needs W3. Card FLEXD-1. Size S. flexd 0.4.1.

## Why

The page speaks German, and the messages on the phones do not: `GET /api/v1/messages/news`, the MQTT topic and the files for Home Assistant and
Node-RED are English only. In the first house they had to be translated by hand.

## The behaviour

- **One setting**, `language` (`en` or `de`, default `en`): texts and answer buttons of all messages, over every door. flexd cannot find it out: a
  message has no browser that names its language.
- **One source** for these texts and those of the page.
- **The files for Home Assistant and Node-RED** have a choice of language for what they say themselves. They have to work when flexd is away, so
  they carry their texts; the same source writes them, and a test compares.
- In English every message stays as it was.
- No English in a German message. A reason or refusal that flexd only has in English is left out.

## Done when

- Tests: each kind of message in both languages, over REST and MQTT; English word for word as in 0.4.0; the files carry the texts of the source.
- Both client stands pass, in English and in German.
- Settings, guides, changelog. The rules of "Keep it small".

## Outcome (2026-12-26)

- **`language: de`** (`FLEXD_LANGUAGE`): texts, answer buttons and titles of all messages, over REST and MQTT, for the household and for whoever looks after
  flexd. A machine without a name is then called what it is, "Geschirrspüler", also in `name` of a need.
- **One source**: `page/text.json` has every text of the page, of the messages and of the problems, in both languages. The page fetches it and says so when it
  cannot; flexd reads it (`words.py`).
- **The files** ask for the language of what they say themselves. `python -m tests.client_words` writes the texts each one uses into it, and a test
  fails when they differ. *What the household has to do* has no texts of its own and follows the setting.
- **English is as it was**: 19 messages of all kinds, made with 0.4.0 and with this version, are the same byte for byte. On the wall display the wording follows the messages now ("Next: Dryer").

Checked: `tests/test_words.py` (28 cases), suite 1960 passed, `E2E OK`; `flexd-stand-ha` and `flexd-stand-node-red` OK, each in English and in German. `simplify` with four reviewers;
`gpt-6.3-astra`: 7 findings, 6 fixed, then 2, both fixed. The worst: a new text had overwritten one of the car card. Source +136/-62 without the texts themselves.

Left as it is: washing is the word also for a dishwasher that somebody has set to `attended: end`, in both languages, as in 0.4.0. What flexd refuses, and why it found
no time, exists in English only; a German message says that much and no reason.

Not checked: a real phone. The files that were translated by hand in the first house were not touched; importing them again brings the same in German.
