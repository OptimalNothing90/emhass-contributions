# Reporting and contributing

flexd is a small project with one maintainer. A report of what happened in a real house is worth as much as code.

## Report a problem

[Open an issue](https://github.com/OptimalNothing90/emhass-contributions/issues/new?template=flexd.yml): what you did, what you expected, what flexd said or did. Then paste what this prints, in the `flexd` folder:

```bash
docker compose exec -T flexd python -c '
import os, httpx, flexd
token = os.environ.get("FLEXD_API_TOKEN")
auth = {"Authorization": "Bearer " + token} if token else {}
get = lambda path: httpx.get("http://localhost:8321/api/v1/" + path, headers=auth).json()
s = get("status")
print("flexd", flexd.__version__, "| state", s["state"], "| EMHASS", s["emhass"], "| problem", (s["problem"] or {}).get("code"))
print("changed settings:", ", ".join(x["name"] for x in get("settings") if x["origin"] != "default"))
'
```

On Unraid write `docker exec flexd` instead of `docker compose exec -T flexd`. It prints the version, the state and the **names** of the settings that are not at their default (Compose sets some of them), no values, no addresses, no tokens and nothing about your house.

Logs help, too, but read them before you paste them: they can name your machines, your cars and addresses in your network.
**Never paste** `.env`, `flexd.yaml`, the output of `docker compose config`, a link to flexd's page or a plan: a plan shows when a house is empty.

A security problem you would rather not describe in public: open an issue that says only that you have one, without details, and ask for a private way to send them.

## Change the code

[For developers](docs/developers.md) says where what is and how to try a change. In short:

```bash
git clone https://github.com/OptimalNothing90/emhass-contributions.git && cd emhass-contributions/prototypes/flexd
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q
```

Open a pull request with the test that shows what you fixed. For something larger, open an issue first, so that nobody builds what is not wanted. flexd stays small: what EMHASS or your home automation can do already stays there.

## Licence

flexd is under the [MIT licence](LICENSE), like EMHASS. What you send in is under it, too.
