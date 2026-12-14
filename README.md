<h1 align="center">⚡ Zai Service</h1>
<h3 align="center">Automated Growtopia Service Ticketing, Live Stock &amp; Order Fulfillment Bot for Discord</h3>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/Discord.py-2.4+-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Discord.py" />
  <img src="https://img.shields.io/badge/Storage-GitHub%20Gist%20JSON-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub Gist JSON" />
  <img src="https://img.shields.io/badge/Deploy-Render%20Free%2024%2F7-46E3B7?style=for-the-badge&logo=render&logoColor=black" alt="Render Free" />
</p>

<p align="center">
  <i>A streamlined Growtopia service shop bot built for speed and reliability — replacing cluttered ticket channels with dedicated World Services (with live stock), Extra Services &amp; Quest Services (no stock, full reporting), auto-assigned roles, DM order receipts, and a real-time admin fulfillment queue.</i>
</p>

---

## ✨ Core Features

| Feature | How It Works |
| :--- | :--- |
| 🌍 **World Services (With Stock)** | Dedicated channels (`#clear-world`, `#clear-undersea-water`, `#clear-undersea-auto`) with live stock counts, soft reservations on active orders, permanent deduction on **Done**, 100% release on **Cancel**, and manual restock/deduct commands. |
| ✨ **Extra Services (No Stock)** | Dedicated channels (`#harvest-service`, `#gaut-harvest-service`, `#gaut-service`, `#plant-service`, `#splice-service`, `#clear-world-service`, `#clear-undersea-service`, `#clear-other-blast`, `#place-and-break`, `#place-collect-transfer-service`, `#level-service`) that stay open without stock caps while logging every order into reports. |
| 🎯 **Quest Services (No Stock)** | 12 dedicated quest channels (`#fossil`, `#shatter`, `#crime`, `#kill`, `#provider`, `#cooking`, `#pet-battle`, `#lobster`, `#synthetic`, `#harvest`, `#plant`, `#splice`) open without stock caps and tracked in `#service-reports`, `#order-logs`, and `/report`. |
| 📝 **Instant Modal Ordering** | No back-and-forth ticket chatter — clients click **Order Service** and enter their **GrowID** and **Quantity** in a clean popup form. |
| 📬 **DM Receipts & Live Updates** | Clients receive a formatted order confirmation form directly in DMs, followed by live updates when an admin assigns a **Meeting World**, completes the order, or cancels it. |
| 🛠️ **Admin Order Queue** | New requests appear as interactive Order Cards in a private `#admin-orders` channel: **Confirm & Set World** (via modal) ➔ **Mark Done** or **Cancel** — all inside Discord with no web dashboard needed. |
| 📊 **Live Sales Reports & Audit Logs** | Private `#service-reports` live board (with **Today / 7 Days / Month / All Time** buttons), `#order-logs` audit feed, and `/report` command across **World, Extra, and Quest Services**. |
| 🎭 **Role Hierarchy & Auto-Assign** | Built-in `/setup_roles` provisions `👑 Owner`, `🛡️ Admin`, `⚡ Zai Service Staff`, `🛒 Verified Buyer` *(auto-assigned on first **Done** order)*, and `👤 Member` *(auto-assigned on join)*. |
| ⭐ **Trusted Reviews & Ratings** | Dedicated `⭐ • Trusted & Reviews` category with verified 1–5★ rating cards, a live average-rating summary board, and an automatic **Rate Your Service** button inside every Order Completed DM. |
| ⏳ **Per-Service Cooldowns** | Enforces a **10-minute per-service cooldown** per user (persisted across restarts) plus button anti-spam guards. |
| 🛡️ **429 Rate-Limit Protection** | Coalesced/debounced panel edits, smart slash-command hash syncing, cache-first Discord calls, and Render shared-IP exponential restart backoff (`exit 42`). |
| 💾 **Zero-Loss Cloud JSON State** | Dynamically syncs `state.json` to a private **GitHub Gist** (with local JSON fallback for dev) so stocks, panels, active orders, and report counters survive every cloud redeploy. |

---

## 🔄 Order & Stock Lifecycle

```mermaid
flowchart LR
    Client(("👤 Client")) -->|"1. Click Order (GrowID + Qty)"| Panel["📌 Service Channel Panel"]
    Panel -->|"2. DM Receipt + Reserve (if Stocked)"| Queue["📋 Admin Order Queue (Pending)"]
    Queue -->|"3. Admin Confirms (Set Meeting World)"| Active["🌍 In Progress (DM World to Client)"]
    Active -->|"4a. Mark Done"| Done["✅ Completed (Deduct Stock + Log Report)"]
    Active -->|"4b. Cancel"| Cancel["❌ Cancelled (Release Stock + Log Report)"]
    Queue -->|"Cancel"| Cancel
```

---

## 🏪 Service Categories & Channels

Provisioned automatically via **`/setup_server`** and extensible via `/service add|edit|remove`:

### 🌍 World Services *(With Stock)*
| Channel | Service | Description |
| :--- | :--- | :--- |
| `#clear-world` | 🧹 **Clear World** | Cleared Growtopia world ready for building or farming |
| `#clear-undersea-water` | 🌊 **Clear Undersea Water** | Cleared undersea world with full water |
| `#clear-undersea-auto` | 🌀 **Clear Undersea Auto** | Cleared undersea world with auto portal links |

### ✨ Extra Services *(No Stock • Included in `/report`)*
| Channel | Service |
| :--- | :--- |
| `#harvest-service` | 🌾 **Harvest Service** |
| `#gaut-harvest-service` | 🤖 **GAUT Harvest Service** |
| `#gaut-service` | ⚙️ **GAUT Service** |
| `#plant-service` | 🌱 **Plant Service** |
| `#splice-service` | 🧬 **Splice Service** |
| `#clear-world-service` | 🪓 **Clear World Service** |
| `#clear-undersea-service` | 🐚 **Clear Undersea Service** |
| `#clear-other-blast` | 💥 **Clear Other Blast** |
| `#place-and-break` | ⛏️ **Place and Break** |
| `#place-collect-transfer-service` | 📦 **Place, Collect & Transfer Service** |
| `#level-service` | ⬆️ **Level Service** |

### 🎯 Quest Services *(No Stock • Included in `/report` & `#service-reports`)*
| Channel | Service | Channel | Service |
| :--- | :--- | :--- | :--- |
| `#fossil` | 🦴 **Fossil Quest** | `#pet-battle` | 🐾 **Pet Battle Quest** |
| `#shatter` | 💎 **Shatter Quest** | `#lobster` | 🦞 **Lobster Quest** |
| `#crime` | 🚨 **Crime Quest** | `#synthetic` | 🧪 **Synthetic Quest** |
| `#kill` | ⚔️ **Kill Quest** | `#harvest` | 🌾 **Harvest Quest** |
| `#provider` | 🐔 **Provider Quest** | `#plant` | 🌱 **Plant Quest** |
| `#cooking` | 🍳 **Cooking Quest** | `#splice` | 🧬 **Splice Quest** |

### ⭐ Trusted & Reviews
| Channel | Purpose |
| :--- | :--- |
| `#reviews-and-ratings` | Pinned live **Trust & Rating Summary Board** (`⭐ Avg / 5.0` + star breakdown) and verified review cards |
| `#receipt-order` | Automatic verified **Done** order receipts posted publicly as proof of completed transactions |
| `#vouches` | Open channel for free-form client vouches & completed trade screenshots |

### 🔒 Private Admin Channels
| Channel | Purpose |
| :--- | :--- |
| `#admin-orders` | Interactive order queue (`Confirm & Set World` ➔ `Mark Done` / `Cancel`) |
| `#stock-control` | Live stock control panel with clickable **Restock**, **Manual Deduct**, **Set Stock**, and **Refresh** buttons |
| `#service-reports` | Live auto-updating summary report board with **Today / 7 Days / Month / All Time** buttons |
| `#order-logs` | Chronological audit log of every Done/Cancelled order (World, Extra & Quest) and stock update |

### 🎭 Server Roles (`/setup_roles`)
| Role | Access / Automation |
| :--- | :--- |
| `👑 Owner` | Full `Administrator` access to everything |
| `🛡️ Admin` | Full server moderation, order queue, reports, logs & stock control |
| `⚡ Zai Service Staff` | Order queue (`Confirm` / `Done` / `Cancel`), reports, logs & `/stock` |
| `🛒 Verified Buyer` | **Auto-assigned** on a client's first completed **Done** order |
| `👤 Member` | **Auto-assigned** automatically when new members join |

---

## 📂 Project Structure

```text
zai-service/
├── data/
│   └── state.json              # Local dev fallback (synced to Private GitHub Gist in prod)
├── src/
│   ├── bot.py                  # Main Discord bot entrypoint, persistent views & 429 guard
│   ├── cogs/
│   │   ├── server_setup.py     # /setup_server & dynamic /service add|edit|remove commands
│   │   ├── roles.py            # /setup_roles + auto Member & Verified Buyer assignment
│   │   ├── reviews.py          # Verified 1-5★ reviews, DM rating button & live Trust Board
│   │   ├── ticketing.py        # Client panels, Order Modal, DM receipts & 10m cooldowns
│   │   ├── admin_orders.py     # Admin queue cards, Confirm World modal, Done & Cancel flows
│   │   ├── stock_manager.py    # Live #stock-control panel + /stock & /cooldown_clear
│   │   └── reports.py          # Live #service-reports board & /report (World + Extra + Quest)
│   └── utils/
│       ├── storage.py          # Async-locked GitHub Gist JSON + permanent report stats
│       ├── rate_limiter.py     # Panel edit debouncer, button anti-spam & per-order locks
│       └── helpers.py          # Embed builders, permission checks & formatting utilities
├── .env.example                # Environment variable template
├── .gitignore                  # Protects .env, venv, caches, and local data
├── Dockerfile                  # Cloud-ready Python 3.12 container image
├── render.yaml                 # One-click Free Render.com deployment blueprint
├── requirements.txt            # Python dependencies
└── run_bot.py                  # Unified launcher (Healthcheck HTTP server + Bot supervisor)
```

---

## 🚀 Running Locally

1. **Create & activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your `DISCORD_BOT_TOKEN` and `GUILD_ID`.
   *(Leave `GIST_ID` and `GITHUB_TOKEN` empty locally to automatically use `data/state.json`.)*
3. **Launch the bot:**
   ```powershell
   python -u run_bot.py
   ```

---

## ☁️ 100% Free 24/7 Cloud Deployment (Render.com + UptimeRobot)

`run_bot.py` runs both a lightweight `/health` HTTP server (bound to `$PORT`) and the `zai-service` Discord bot inside a **single unified process**, allowing **Free (`$0/month`)** hosting on Render's Free Web Service:

1. Push this repository to GitHub *(your `.env` is excluded by `.gitignore`)*.
2. On **[Render.com](https://render.com)**, create a **New Web Service** connected to your repo:
   * **Runtime:** `Python 3` (or `Docker`)
   * **Build Command:** `pip install -r requirements.txt`
   * **Start Command:** `python -u run_bot.py`
3. Add your **Environment Variables** in Render:
   * `DISCORD_BOT_TOKEN` — Your Discord Bot Token
   * `GUILD_ID` — Target Discord Server ID
   * `GITHUB_TOKEN` — GitHub Personal Access Token (`gist` scope only)
   * `GIST_ID` — Private GitHub Gist ID for persistent `state.json`
   * `TIMEZONE` — e.g. `Asia/Manila`
4. Keep the free container awake 24/7 by pointing a free 5-minute **[UptimeRobot](https://uptimerobot.com)** monitor at `https://<your-app>.onrender.com/health`.

---

<p align="center">
  <b>⚡ Zai Service</b> • Built with Python &amp; <code>discord.py</code> for Growtopia Service Shops
</p>
