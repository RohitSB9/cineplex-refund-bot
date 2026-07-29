# cineplex-refund-bot

Polls Cineplex showtimes for specific movie/theatre combos and posts a Discord
alert when seats matching your filters (adjacent count) just became available
— i.e. someone refunded/released them.

## How it works

- `main.py` loops every `poll_interval_seconds`, and for each `watches` entry
  in `config.yaml`, fetches current showtimes + seat maps and diffs seat
  availability against the last poll (`state.json`).
- `seat_logic.py` finds runs of consecutive-column seats within a row and
  filters to runs touched by a seat that *just* opened up.
- `notifier.py` posts a Discord embed via webhook when a match is found.
- `cineplex_client.py` is the only file with placeholder/TODO code — it needs
  real Cineplex endpoint details (see below).

## 1. Capture the real Cineplex API endpoints

Cineplex's seat map is loaded dynamically, so it doesn't show up in page
source — you need to grab it from DevTools once:

1. Open cineplex.com in Chrome/Edge, open DevTools (F12) → **Network** tab →
   filter to **Fetch/XHR**.
2. Pick a movie → theatre → showtime, walk through to the seat map screen.
3. In the Network list, find:
   - The request that returns **showtimes** for a movie/theatre/date (a list
     with times + showtime IDs).
   - The request that returns the **seat map** for a specific showtime (rows,
     columns, seat status).
4. For each, right-click → Copy → Copy as cURL (or just copy the Request URL
   and note any required headers/params), and open the **Response** tab to
   see the JSON shape.
5. Paste both into `cineplex_client.py`:
   - Set `SHOWTIMES_URL` / `SEAT_MAP_URL`.
   - Update `_parse_showtimes` / `_parse_seat_map` to match the real JSON
     keys (they currently assume a generic shape as a starting point).

## 2. Configure

`config.yaml` is gitignored because it ends up holding your real Discord
webhook URL — treat that URL as a secret (anyone with it can post to your
channel). `config.yaml.example` is the tracked template; copy it and fill in
your own values:

```bash
cp config.yaml.example config.yaml
```

Edit `config.yaml`:
- `discord_webhook_url` — Discord → Server Settings → Integrations →
  Webhooks → New Webhook → Copy URL.
- `watches` — one entry per movie/theatre/date you want tracked, with
  `min_adjacent_seats` for your filter.
- `poll_interval_seconds` — keep this at 20-60s. Polling harder than that
  risks Cineplex rate-limiting or blocking your IP.

This hits an undocumented internal Cineplex API rather than a public one —
keep polling conservative and use this for personal, low-volume checking
rather than anything aggressive.

## 3. Run locally to test

```bash
pip install -r requirements.txt
python main.py
```

Watch the console output; it logs every poll cycle and any matches. Trigger
a test alert by lowering `min_adjacent_seats` to 1 temporarily against a
showtime you know has open seats.

## 4. Deploy for free, 24/7 (Oracle Cloud Always Free tier)

Oracle's Always Free tier includes a small ARM VM that never expires — good
enough for a lightweight polling loop. The bot only makes outbound requests
(to Cineplex and Discord) — it never listens for inbound traffic, so no
ports need to be opened.

1. Sign up at oracle.com/cloud/free. Card is required for identity
   verification only — Always Free resources are never billed. **Pick your
   home region carefully — you cannot change it after signup**, and free ARM
   capacity availability varies a lot by region.
2. Compute → Instances → **Create Instance**:
   - Image: **Ubuntu 22.04** (Canonical).
   - Shape: click *Change shape* → **Ampere** → `VM.Standard.A1.Flex`. The
     free tier includes up to 4 OCPUs / 24GB RAM total across A1 instances —
     1 OCPU / 6GB is already generous for this bot, but there's no downside
     to taking more since it's free.
   - Networking: let it auto-create a new VCN via the default "quick create"
     option — this sets up a public subnet + internet gateway, which is all
     outbound-only traffic needs. No security list/ingress changes required.
   - Add your SSH public key (or download the one Oracle generates for you).
   - **If instance creation fails with "Out of host capacity"**: this is a
     very common issue for the free A1.Flex shape. Just retry — capacity
     frees up sporadically throughout the day. If your account has access to
     multiple availability domains, try each one.
3. SSH into the instance, then:
   ```bash
   ssh -i /path/to/key ubuntu@<instance-public-ip>
   sudo apt update && sudo apt install -y python3-pip python3-venv
   git clone <your repo, or scp this folder over> cineplex-refund-bot
   cd cineplex-refund-bot
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   cp config.yaml.example config.yaml   # then fill in your real values
   nano config.yaml
   ```
4. Create a systemd service so it runs forever and restarts on crash/reboot:
   ```ini
   # /etc/systemd/system/cineplex-bot.service
   [Unit]
   Description=Cineplex refund watcher
   After=network.target

   [Service]
   WorkingDirectory=/home/ubuntu/cineplex-refund-bot
   ExecStart=/home/ubuntu/cineplex-refund-bot/venv/bin/python main.py
   Restart=always
   RestartSec=10
   User=ubuntu

   [Install]
   WantedBy=multi-user.target
   ```
5. Enable it:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now cineplex-bot
   sudo journalctl -u cineplex-bot -f   # tail logs
   ```

That's it — it'll poll continuously and post to Discord the moment a match
shows up, at zero cost.

**Updating the code later**: pull/copy your changes over, then
`sudo systemctl restart cineplex-bot`. **Stopping it**:
`sudo systemctl disable --now cineplex-bot`.

## Troubleshooting

- **`403`/`401` from Cineplex** — the endpoint likely needs session cookies,
  a CSRF/API token, or an anti-bot header (e.g. Akamai) that a plain
  `requests.Session()` doesn't send. Recheck the captured DevTools request
  for any `Cookie`, `Authorization`, or custom `X-*` headers and add them to
  the `session.headers` block (or a cookie jar) in `cineplex_client.py`.
- **Empty showtimes / seat map, no errors** — the query params or JSON path
  in `_parse_showtimes`/`_parse_seat_map` don't match the real response.
  Print `resp.json()` once to see the actual shape and adjust the parsing.
- **`KeyError` inside `_parse_*`** — same cause as above: the placeholder
  code assumes generic key names (`"id"`, `"startTime"`, `"status"`, etc.)
  that need to be swapped for whatever Cineplex actually returns.
- **Bot looks alive but no alerts ever fire** — `main.py` catches and logs
  exceptions per-watch so one bad watch doesn't kill the loop; tail
  `journalctl -u cineplex-bot -f` (or console output locally) to see if a
  watch is silently erroring every cycle. Temporarily set
  `min_adjacent_seats: 1` against a showtime you know has open seats to
  confirm the alert path itself works end-to-end.
- **Getting rate-limited/blocked** — back off `poll_interval_seconds`
  further; repeated fast polling from one IP is the most likely cause.
- **Stale results after fixing `cineplex_client.py`** — delete `state.json`
  so the next poll doesn't diff against old/invalid seat IDs.

## Notes

- `state.json` is local memory of last-seen seat availability per showtime;
  delete it to reset.
- If Cineplex requires session cookies or anti-bot headers for these
  endpoints, copy those headers from the captured request into the
  `session.headers` block in `cineplex_client.py`.
- `config.yaml` and `state.json` are gitignored; `config.yaml.example` is the
  tracked template — copy it to `config.yaml` and fill in your own webhook
  URL and watches.
