# Self-Hosted Stalwart Mail Server for LM-Sanctuary

This folder provides a lightweight, self-hosted **Stalwart Mail Server** deployment designed for LM-Sanctuary's **Self-Hosted Email Onboarding** and **MessagesModule** (`IMAP`/`SMTP` + Management API provisioning).

## 1. Quick Start (Local / VPS)

1. Edit `stalwart.toml` and replace `mail.example.com` and `example.com` with your real mail hostname and domain.
2. Export a strong admin secret (used only during Sanctuary signup provisioning; Sanctuary never persists it):
   ```bash
   export STALWART_ADMIN_SECRET="$(openssl rand -base64 24)"
   docker compose up -d
   ```
3. Verify Stalwart's Management API is reachable on loopback (or over your private Tailscale/SSH tunnel):
   ```bash
   curl -u "admin:${STALWART_ADMIN_SECRET}" http://127.0.0.1:8080/api/principal?limit=5
   ```
4. In LM-Sanctuary, open **Settings → Accounts** (or **Messages → Set Up Self-Hosted Email**):
   - Choose **Provision New Address (Stalwart)**
   - Enter your desired username, domain (`example.com`), Stalwart Admin URL (`http://127.0.0.1:8080` or your private HTTPS/Tailscale admin URL), Admin User (`admin`), Admin Secret, and public IMAP/SMTP host (`mail.example.com`).
   - Sanctuary provisions `user@example.com` via `POST /api/principal`, generates a strong random mailbox password, stores it strictly in your encrypted `.kdbx` / Sanctuary vault, and anchors your Fediverse + Matrix accounts to that email address.

## 2. Production DNS Checklist (Required for External Delivery)

| Record | Host | Value |
| --- | --- | --- |
| `A` / `AAAA` | `mail.example.com` | Your server's public IPv4 / IPv6 |
| `MX` | `example.com` | `10 mail.example.com.` |
| `TXT` (SPF) | `example.com` | `v=spf1 mx -all` |
| `TXT` (DKIM) | `default._domainkey.example.com` | Copy auto-generated key from Stalwart Admin UI (`Settings → DKIM`) |
| `TXT` (DMARC) | `_dmarc.example.com` | `v=DMARC1; p=quarantine; rua=mailto:postmaster@example.com` |
| `PTR` (rDNS) | Your VPS IP | `mail.example.com` (configure in your VPS provider panel) |

## 3. Security Notes

- Port `8080` (Stalwart Management API) is bound to `127.0.0.1` in `docker-compose.yml`. If running Stalwart on a remote VPS, reach it over Tailscale (`https://...ts.net`) or an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 user@vps`) rather than exposing port `8080` to the public internet.
- LM-Sanctuary stores mailbox credentials and cached email strictly encrypted via `packages/shell/vault/social_vault.py` (`data/vault/accounts.sqlite3`), failing closed when your vault is locked.
