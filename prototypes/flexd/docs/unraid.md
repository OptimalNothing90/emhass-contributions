# flexd on Unraid

One container from the image, no Compose and no files. flexd needs an EMHASS it can ask, for example the EMHASS container on the same server; [install, you already run EMHASS](install.md#you-already-run-emhass)
says who may ask it. These steps are checked against the image on a PC, not yet on an Unraid server.

1. In Unraid's terminal, once. flexd does not run as root, so its folder has to belong to the user it runs as (`nobody`):

   ```bash
   mkdir -p /mnt/user/appdata/flexd && chown 99:100 /mnt/user/appdata/flexd
   ```

2. *Docker* → *Add Container*, with *Advanced View* on:

   | Field | Value |
   |---|---|
   | Name | `flexd` |
   | Repository | `ghcr.io/optimalnothing90/flexd:latest` |
   | Network Type | Bridge |
   | Extra Parameters | `--user 99:100 --restart unless-stopped` |
   | WebUI | `http://[IP]:[PORT:8321]/` |

3. Add these with *Add another Path, Port, Variable*:

   | Type | Container side | Value |
   |---|---|---|
   | Port | `8321` | `8321` |
   | Path | `/data` | `/mnt/user/appdata/flexd` |
   | Variable | `FLEXD_TIMEZONE` | `Europe/Berlin`, as in EMHASS |
   | Variable | `FLEXD_EMHASS_URL` | `http://<your-unraid-ip>:5000` |
   | Variable | `FLEXD_EMHASS_TOKEN` | the API token of EMHASS |
   | Variable | `FLEXD_API_TOKEN` | a long random text of your own (`openssl rand -hex 32`) |
   | Variable | `FLEXD_API_TOKEN_FOR_READS` | `true` |

   The port is open to everybody in your network, hence the two last lines ([who can reach what](exposure.md)).

4. *Apply*, then open the WebUI, enter the token and check **Is it working?**. Go on with [the first check](install.md#the-first-check): the first machine.

**MQTT** for Home Assistant: add `FLEXD_MQTT_ENABLED=true`, `FLEXD_MQTT_HOST`, `FLEXD_MQTT_USERNAME` and `FLEXD_MQTT_PASSWORD` of your broker.
Settings that have no variable go into a file: put a [`flexd.yaml`](../flexd.yaml.example) into the appdata folder and add the path `/config/flexd.yaml` for it.

**`/emhass/`:** flexd passes an automation's requests on to EMHASS there ([one address](one-address.md)). From 0.10.0 on, with `FLEXD_API_TOKEN` set, every request there needs that token, reading too, and flexd puts in EMHASS's itself; the EMHASS token that flexd knows works there as well, links do not. Without `FLEXD_API_TOKEN` it asks for EMHASS's, as before.

**Update:** *Check for Updates* on the Docker page. **Back to a version:** put its number after the colon in *Repository*, for example `:0.9.1`. Read [what happens to the data](install.md#what-happens-to-your-data) first.

**Remove:** give your automations their old address back. With MQTT and Home Assistant, delete the machines on flexd's page first, so that Home Assistant loses them too. Then delete the container and its image, and the appdata folder if you want nothing to stay.
