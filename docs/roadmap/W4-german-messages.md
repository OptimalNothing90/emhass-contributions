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
