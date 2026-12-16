# Hosting on Oracle Cloud (free)

The dashboard runs on an Oracle Cloud **Always Free** server, behind a username and password, at
`https://<server-ip-with-dashes>.sslip.io`. The daily update and scan run there on weekdays at 18:30 IST.

## 1. Create the server (about 15 minutes, once)

1. Sign up at <https://signup.cloud.oracle.com>. Pick **India South (Hyderabad)** or **India West (Mumbai)** as the
   home region; it can't be changed later. A card is needed to verify you; Always Free resources are not charged.
2. **Compute → Instances → Create instance**
   - Image: **Canonical Ubuntu 24.04**
   - Shape: **Ampere → VM.Standard.A1.Flex**, 1 OCPU, 6 GB memory (Always Free).
     If it says "out of capacity", try again later or pick **VM.Standard.E2.1.Micro** (also free, slower).
   - Networking: keep "Assign a public IPv4 address" on.
   - SSH keys: **Save private key**. Keep the file, e.g. `C:\Users\<you>\.ssh\oracle.key`.
3. Open the web ports: on the instance page click the **subnet → Default security list → Add ingress rules**:
   - Source CIDR `0.0.0.0/0`, TCP, destination port `80`
   - Source CIDR `0.0.0.0/0`, TCP, destination port `443`
4. Note the instance's **Public IP address**.

## 2. Install the app (on the server)

From PowerShell on your PC:

```powershell
ssh -i C:\Users\<you>\.ssh\oracle.key ubuntu@<public-ip>
```

Then on the server:

```bash
curl -fsSL https://raw.githubusercontent.com/nithinskumar866/tradeagent/main/deploy/oracle/setup.sh | bash
```

It asks for the dashboard username and password, then prints the address.

## 3. Copy your data (on your PC)

```powershell
powershell -ExecutionPolicy Bypass -File deploy\oracle\upload-data.ps1 -Server <public-ip> -Key C:\Users\<you>\.ssh\oracle.key
```

This copies `data\market.db` (trade log, prices, signals) and `config.yaml`. From then on, use the server and stop
logging trades on the PC, or the two will differ.

## Day to day

| Task | Command (on the server) |
|---|---|
| Get the latest code | `bash ~/tradeagent/deploy/oracle/update.sh` |
| Is the dashboard running? | `systemctl status tradeagent` |
| Dashboard errors | `journalctl -u tradeagent -n 100` |
| Last daily run | `tail -50 ~/tradeagent/logs/scheduled_run.log` |
| Next daily run | `systemctl list-timers tradeagent-daily` |
| Run the daily job now | `sudo systemctl start tradeagent-daily` |
| Back up your data to the PC | `scp -i <key> ubuntu@<ip>:tradeagent-data/market.db .` (from the PC) |
| Change the password | `caddy hash-password`, put the result in `/etc/caddy/Caddyfile`, `sudo systemctl reload caddy` |

Your data lives in `~/tradeagent-data` (config.yaml, market.db), separate from the code, so updates never overwrite it.

## Notes

- Yahoo sometimes refuses downloads from cloud servers. If the daily run log shows download errors, the data
  update can keep running on your PC instead.
- Oracle may reclaim Always Free instances that stay almost idle for 7 days. The daily run usually keeps it busy
  enough; upgrading the account to Pay As You Go (still free within the limits) removes that rule.
- The whole-NSE scan (`scan-all`, `nse_all.db`) is not copied; run it on the server if you want it there.
