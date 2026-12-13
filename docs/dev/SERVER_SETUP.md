# 自架 server 手冊：Ubuntu＋Docker＋Tailscale＋Cloudflare Tunnel

> **通用手冊**：與專案無關，可以直接複製到其他專案使用。內容包含：
> - 把一台 x86 小主機裝成 Linux server
> - 用 Docker 跑專案
> - 經 Cloudflare 網域對外，並加上登入保護
>
> 寫給**第一次架 server、第一次用 Docker** 的人：每一步都寫了「做什麼」、「為什麼」、「怎麼確認做對了」。
>
> 指令與 Cloudflare 選單名稱依 2026-12 的官方文件（[Docker](https://docs.docker.com/engine/install/ubuntu/)、[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/get-started/create-remote-tunnel/)、[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/self-hosted-public-app/)）。Cloudflare 介面常改名，對不上時以官方文件為準。

> 📎 **本 repo 專用註記**（複製到其他專案時刪掉這段）：Running Coach 的 [TODO.md N-45](TODO.md#n-45) ①主機、②Cloudflare 試跑照本手冊做；Running Coach 自己的容器化、搬資料、佈版、備份、重灌另寫在 `DEPLOY.md`，決策見 [PLAN.md §11](PLAN.md#11-部署到-minipc-ap-server2026-12-04-定案尚未實作)。

## 目錄

- [0. 開始前](#0-開始前)
- [1. 安裝主機](#1-安裝主機)（一台 server 只做一次）
- [2. Cloudflare 共用設定](#2-cloudflare-共用設定)（一台 server 只做一次）
- [3. 加入一個專案](#3-加入一個專案)（每個專案做一次；第一次建議先拿不機密的專案試跑）
- [4. 日常維運](#4-日常維運)
- [5. 出問題時](#5-出問題時)

**本手冊的架構**：
```
瀏覽器（任何網路）
   │  https://<子網域>.<你的網域>
   ▼
Cloudflare：Access 先檢查你是誰（沒登入就擋下，導到登入頁）
   │
   ▼  Tunnel（server 主動連出去，家裡路由器不用開任何 port）
server ─ cloudflared 容器（全機共用一個）
            │  共用 Docker network「tunnel」
            ├──► 專案 A 的網站容器
            └──► 專案 B 的網站容器

開發機 ──Tailscale──► server 的 SSH（只開在 Tailscale 上）
```

---

## 0. 開始前

### 0.1 看懂本手冊的指令

- 灰底區塊是要**在終端機輸入**的指令。標「開發機 PowerShell」的在 Windows 上執行，其他都在 server 上執行。
- `<角括號>` 要換成你自己的值，例如 `<server 的 IP>` 換成 `192.168.1.50`。角括號本身不用打。
- `sudo` 是「用管理員權限執行」，會問**你在 server 上設的密碼**。輸入密碼時畫面不會顯示任何字，這是正常的，打完按 Enter。
- 從 Windows Terminal 貼上：按右鍵或 `Ctrl+Shift+V`。
- 以 `#` 開頭的那行是說明，不會被執行。
- 本手冊用的範例名稱：server 叫 `homeserver`，使用者叫 `admin`，可以自己換。

### 0.2 準備的東西

| 東西 | 用途 |
|---|---|
| 8 GB 以上的 USB 隨身碟 | 做安裝碟，**裡面的資料會被清掉** |
| 螢幕、鍵盤、網路線 | 安裝時接在主機上；裝好後就可以拔掉 |
| 一個 Cloudflare 上的網域 | 對外網址 |
| 密碼管理器 | 存下表的帳密與 token，**不要寫進任何 repo 或文件** |

**要存進密碼管理器的東西**（做到哪步就存哪項）：

| 項目 | 哪一步產生 |
|---|---|
| server 使用者密碼（`sudo` 會用到） | 1.2 |
| SSH 金鑰的保護密碼（passphrase） | 1.4 |
| Tailscale 帳號 | 1.5 |
| Cloudflare 帳號＋雙重驗證 | 2.1 |
| Tunnel token | 2.5 |
| 各專案的 `.env` 內容（API key 等） | 3.2 |

> ⚠️ 主機上原本的資料**全部會被清掉**。有要留的先備份。

---

## 1. 安裝主機

### 1.1 做安裝 USB、設定 BIOS

1. 在開發機下載 **Ubuntu Server** 最新的 LTS 版：https://ubuntu.com/download/server
   - 2026 年是 26.04 LTS。
   - Docker 官方同時支援 26.04 與 24.04 LTS，選哪個都行。
2. 用 [Rufus](https://rufus.ie/) 或 [balenaEtcher](https://etcher.balena.io/) 把 ISO 寫進 USB。
3. USB 插上主機，開機時連按進入 BIOS 的鍵（常見是 `Del`、`F2`、`F7`，開機畫面會寫）。在 BIOS 裡設定：
   - **斷電復電自動開機**：選項名稱常見的有 `Restore on AC Power Loss`、`AC Power Recovery`、`Power On After Power Failure`，設成 `Power On`。停電後來電，server 會自己開機。
   - **開機順序**：把 USB 排第一。或用開機選單鍵（常見 `F7`、`F11`、`F12`）臨時選 USB 開機。
   - **Secure Boot**：保持開著即可，Ubuntu 支援。

### 1.2 安裝 Ubuntu Server

安裝程式是純文字畫面：方向鍵移動、空白鍵勾選、Enter 確認。以下只列要注意的畫面，沒列的用預設值。

| 畫面 | 怎麼選 | 為什麼 |
|---|---|---|
| Language | **English** | 錯誤訊息是英文，上網查比較容易 |
| Type of installation | `Ubuntu Server`，不要選 minimized | minimized 缺很多常用工具 |
| Network | 插著網路線會自動拿到 IP，記下顯示的位址（例如 `192.168.1.50`） | 1.3、1.4 要用 |
| Storage | 選 `Use an entire disk`。`Set up this disk as an LVM group` 保持勾選 | — |
| Storage：加密 | `Encrypt the LVM group with LUKS`：**只能在安裝時決定**，事後要加只能重灌 | 見下方說明 |
| Storage configuration | 看 `ubuntu-lv`（掛在 `/`）的大小。如果明顯比硬碟小，選它 → `Edit` → 把 Size 改成最大值 | 安裝程式有時只分配部分空間給系統。漏了也能事後補，見 1.3 |
| Profile | Your name 隨意填。**Your server's name** 填例如 `homeserver`，**username** 填例如 `admin`。設一個強密碼，並存進密碼管理器 | server 名稱之後也是它在 Tailscale 上的名稱 |
| Ubuntu Pro | `Skip for now` | 個人使用不需要 |
| SSH configuration | **勾選 `Install OpenSSH server`**。`Import SSH key` 不用選 | 之後要從開發機遠端連進來。金鑰在 1.4 設 |
| Featured server snaps | **全部不要勾，尤其不要勾 `docker`** | snap 版的 Docker 路徑和權限有怪問題。1.7 改裝官方版 |

**要不要全碟加密（LUKS）？**

| | 加密 | 不加密 |
|---|---|---|
| 保護什麼 | 主機或硬碟被偷時，資料讀不出來 | 沒有這層保護 |
| 代價 | 每次開機都要在主機前輸入密碼。停電後來電，服務會一直停著，直到有人去輸入 | 無 |
| 適合 | 存他人個資、主機放在別人也接觸得到的地方 | 放在自己家、資料只有自己的 |

裝完選 `Reboot Now`，畫面提示時拔掉 USB、按 Enter。之後用剛才設的使用者名稱和密碼登入。

### 1.3 第一次登入：更新、時區、固定 IP

**更新套件與設定時區**：

```bash
# 更新所有套件（第一次會跑比較久）
sudo apt update && sudo apt full-upgrade -y

# 時區設成台灣，並確認時間有自動校正
sudo timedatectl set-timezone Asia/Taipei
timedatectl
```

**確認**：輸出要有 `Time zone: Asia/Taipei` 和 `System clock synchronized: yes`。時間不準的話，憑證、登入、「今天是幾號」都會出錯。

**檢查硬碟空間**：

```bash
# 看硬碟空間有沒有都用上
df -h /
```

如果 `/` 的 `Size` 明顯比硬碟小（例如 512 GB 的硬碟只顯示 100G），把剩下的空間補上：

```bash
sudo lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv
df -h /
```

**固定 IP**：到家裡路由器的管理頁面設定「DHCP 保留（DHCP reservation）」，讓 server 每次都拿到同一個 IP。設定時需要網卡的 MAC 位址，用下面的指令查：

```bash
# 找 192.168. 開頭的那張網卡，記下它的 inet（IP）和 link/ether（MAC）
ip addr
```

各家路由器的選單名稱不同，通常在「LAN」、「DHCP」或「位址保留」底下。

### 1.4 SSH 金鑰登入，關掉密碼登入

**為什麼**：密碼有可能被猜中，金鑰幾乎不可能。之後佈版、遠端操作都靠這把金鑰。

**① 在開發機產生金鑰**（已經有 `~/.ssh/id_ed25519` 的話跳過這步）

開發機 PowerShell：
```powershell
ssh-keygen -t ed25519 -C "dev-pc"
```
- 問存放位置時，直接按 Enter。
- 問 passphrase 時，設一個並存進密碼管理器。這樣金鑰檔就算被偷，也不能直接拿來用。

**② 把公鑰放到 server**

開發機 PowerShell：
```powershell
Get-Content $env:USERPROFILE\.ssh\id_ed25519.pub | ssh <使用者名稱>@<server 的 IP> "mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```
- 第一次連線會問 `Are you sure you want to continue connecting`，輸入 `yes`。
- 接著輸入 server 的密碼。

**③ 確認金鑰能登入**

開發機**另開一個新的** PowerShell 視窗：
```powershell
ssh <使用者名稱>@<server 的 IP>
```
**確認**：沒有問 server 的密碼就直接登入了。如果你有設 passphrase，會先問 passphrase，那是金鑰的密碼，不是 server 的密碼。

> ⚠️ **③ 沒成功之前，不要做 ④**。不然會把自己鎖在門外，只能接回螢幕和鍵盤救。

**④ 關掉密碼登入與 root 登入**（在 server 上執行）

```bash
sudo tee /etc/ssh/sshd_config.d/10-hardening.conf > /dev/null <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF

# 先檢查設定檔沒寫錯（沒有輸出就是 OK），再重啟 SSH
sudo sshd -t && sudo systemctl restart ssh

# 確認實際生效的值
sudo sshd -T | grep -Ei 'passwordauthentication|kbdinteractive|permitrootlogin'
```
**確認**：三行都是 `no`。

> 📌 **檔名用 `10-` 開頭是故意的**：SSH 遇到同一個設定，**採用最先讀到的值**。資料夾裡可能有安裝程式留下的 `50-cloud-init.conf`，裡面寫著 `PasswordAuthentication yes`。檔名排在它前面，我們的設定才會生效。

**⑤ 再確認一次，才關舊視窗**

再開一個新視窗，確認還登得進去，然後才關掉舊視窗。重啟 SSH 不會中斷已經連線中的視窗，所以舊視窗可以留著當退路。

### 1.5 Tailscale

**為什麼**：之後 SSH 只開在 Tailscale 上。人在外面也能連，但區網和網際網路都看不到 SSH。

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```
`tailscale up` 會印出一個網址，用開發機的瀏覽器打開，登入你的 Tailscale 帳號。

到 [Tailscale 管理頁](https://login.tailscale.com/admin/machines) 做兩件事：

1. **關閉 key 過期**：找到 `homeserver` → 點右邊 `...` → **`Disable key expiry`**。
   不關的話，大約半年後 server 會自己掉出 Tailscale，到時只能接螢幕救。
2. **確認 MagicDNS 有開**（在 `DNS` 分頁）：開了之後，可以直接用名稱 `homeserver` 連線，不用記 IP。

**確認**：開發機（Tailscale 要開著）在 PowerShell 執行：
```powershell
ssh <使用者名稱>@homeserver
```

**順手設定開發機的 SSH 捷徑**：在開發機建立或編輯 `%USERPROFILE%\.ssh\config`，加入：
```
Host homeserver
    HostName homeserver
    User <使用者名稱>
```
之後只要打 `ssh homeserver`。

### 1.6 防火牆（ufw）

**為什麼**：預設擋掉所有連進來的連線，只放行從 Tailscale 來的 SSH。

Cloudflare Tunnel 是 server **主動往外連**，所以：
- 不需要對外開任何 port。
- 路由器**不用設 port forwarding**。

> ⚠️ 這一步請**透過 Tailscale 連線**（`ssh homeserver`）來做。做完之後，用區網 IP 就連不到 SSH 了，這是預期的結果。

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow in on tailscale0 to any port 22 proto tcp
sudo ufw enable
sudo ufw status verbose
```
`ufw enable` 會警告可能中斷 SSH 連線，輸入 `y` 繼續。

**確認**：
- 狀態顯示 `Status: active`，規則裡有 `22/tcp on tailscale0  ALLOW IN`。
- 開發機開一個新視窗，`ssh homeserver` 仍然能登入。

> ⚠️ **Docker 開出的 port 會繞過 ufw**：Docker 會直接改 iptables，ufw 擋不住。所以容器**不要**用 `ports:` 把 port 開到 `0.0.0.0`。需要從 Tailscale 直接連的話，只綁 Tailscale IP，見 3.2。

### 1.7 Docker

依 [Docker 官方的 Ubuntu 安裝說明](https://docs.docker.com/engine/install/ubuntu/)：

```bash
# ① 移除可能衝突的非官方套件（顯示沒有安裝也沒關係）
sudo apt remove $(dpkg --get-selections docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc | cut -f1)

# ② 加入 Docker 官方套件來源
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update

# ③ 安裝
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

**讓自己的帳號不用每次都打 `sudo docker`**：
```bash
sudo usermod -aG docker $USER
```
然後**登出再登入**（先 `exit`，再 `ssh homeserver`），群組設定才會生效。

> ⚠️ 官方文件原文：「The `docker` group grants root-level privileges to the user.」加入 `docker` 群組就等於有 root 權限，所以 server 上只放你自己的帳號。

**設定 log 自動輪替**：不設的話，容器的 log 會一直累積，最後塞滿硬碟。

```bash
sudo tee /etc/docker/daemon.json > /dev/null <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
EOF
sudo systemctl restart docker
```
這個設定只對**之後新建的容器**有效。

**確認**：
```bash
docker run --rm hello-world
docker compose version
systemctl is-enabled docker
```
三個指令的結果依序應該是：
- 看到 `Hello from Docker!`
- 印出 Compose 的版本號
- 顯示 `enabled`（Ubuntu 上 Docker 預設會開機自動啟動）

**建立所有專案共用的 Docker network**：2.6 和第 3 節都會用到。

```bash
docker network create tunnel
```

### 1.8 自動安全更新、重開機、不休眠

**自動安全更新**：Ubuntu Server 預設就會自動安裝安全更新，這裡只是確認一下。

```bash
cat /etc/apt/apt.conf.d/20auto-upgrades
```
**確認**：兩行的值都是 `"1"`。如果檔案不存在，執行：
```bash
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades   # 選 Yes
```

**更新後重開機**：自動更新預設**不會自己重開機**。有更新需要重開時，SSH 登入的歡迎訊息會出現 `*** System restart required ***`。也可以自己查：

```bash
sudo apt install -y needrestart      # 通常已經裝好
ls /var/run/reboot-required          # 這個檔案存在，就代表需要重開
```

接下來二選一：

- **手動重開**：看到提示後，找方便的時間執行 `sudo reboot`。**每月至少檢查一次。**
- **自動重開**：在 `/etc/apt/apt.conf.d/50unattended-upgrades` 設定以下兩行：
  - `Unattended-Upgrade::Automatic-Reboot "true";`
  - `Unattended-Upgrade::Automatic-Reboot-Time "04:00";`

**關掉休眠**：server 不該睡著。

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

### 1.9 驗收：重開機與斷電測試

1. **重開機測試**：執行 `sudo reboot`，等 1–2 分鐘後，從開發機 `ssh homeserver`。能直接連上，代表 Tailscale 和 SSH 都會自動啟動。
2. **拔插頭測試**：直接拔掉主機電源，等 10 秒再插回去，**不要按電源鍵**。幾分鐘後要能 `ssh homeserver`，代表 BIOS 的斷電復電設定有效。
3. **Docker 檢查**：登入後執行 `docker run --rm hello-world`，確認 Docker 正常。

三項都通過，主機就裝好了。螢幕和鍵盤可以拔掉。

---

## 2. Cloudflare 共用設定

這一節每台 server 只要做一次，之後所有專案共用。

### 2.1 網域交給 Cloudflare 管

- **網域是在 Cloudflare 買的**：已經設定好了，跳過這步。
- **網域是在別家買的**：
  1. 到 Cloudflare 主控台加入網域，選 Free 方案。
  2. Cloudflare 會給你兩個 nameserver。到原本買網域的網站，把 nameserver 改成這兩個。
  3. 等 Cloudflare 顯示網域狀態為 **Active**。可能只要幾分鐘，最久要一兩天。

**順手做**：Cloudflare 帳號開啟雙重驗證。這個帳號決定誰能進你的網站，很重要。

### 2.2 開通 Zero Trust

在 Cloudflare 主控台的左側選單點 **Zero Trust**。第一次進入會有引導流程：

1. 取一個 team name。它會變成登入頁的網址：`<team name>.cloudflareaccess.com`。
2. 選 **Free** 方案。官方說明：選免費方案**仍需要填付款資料，但不會扣款**。

### 2.3 開啟「Email 一次性密碼」登入

**為什麼**：登入時，Cloudflare 會寄驗證碼到你的信箱，不必另外接 Google 或 GitHub 帳號。新開的 Zero Trust **預設沒有這個選項**，要自己加。

路徑：**Zero Trust → Integrations → Identity providers → Add new identity provider → One-time PIN**。

### 2.4 建一條可共用的登入規則（policy）

路徑：**Zero Trust → Access controls → Policies → Add a policy**

| 欄位 | 填什麼 |
|---|---|
| Policy name | `owners` |
| Action | `Allow` |
| Rules（Include） | 選 `Emails`，填你的 email |

> 📌 所有專案都套用這條規則。以後要讓別人也能進來，只要在這裡加 email，不用一個一個網站去改。
> 如果某個專案只想開放給特定的人，就另外建一條規則，例如 `projectA-users`。

### 2.5 建立 Tunnel，拿到 token

一台 server 只需要一條 Tunnel，所有專案共用。

路徑：**Networking → Tunnels → Create a tunnel**

1. 名稱填 server 的名字，例如 `homeserver`。
2. 下一頁會要你選作業系統，並顯示一段安裝指令。**不要照著執行**，我們改用 Docker Compose 來跑。
3. 指令裡 `--token` 後面那一長串（通常是 `eyJ` 開頭）就是 **Tunnel token**。把它複製下來，存進密碼管理器。

> ⚠️ **Tunnel token 等同密碼**：拿到的人可以冒充你的 server，接上你的網域。不要貼到聊天、截圖或任何 repo 裡。

這一頁先不要按 Continue。做完 2.6、讓 server 連上之後，再回來繼續。

### 2.6 在 server 上啟動 cloudflared

**建立資料夾，並存好 token**：

```bash
sudo mkdir -p /srv/cloudflared
sudo chown $USER:$USER /srv/cloudflared
cd /srv/cloudflared

nano .env
```
在 nano 裡輸入下面這一行（換成你的 token），然後：
- 按 `Ctrl+O`、再按 Enter 存檔
- 按 `Ctrl+X` 離開

```
TUNNEL_TOKEN=<你的 Tunnel token>
```

```bash
# 只有自己能讀這個檔
chmod 600 .env
```

**查好版本號**：到 [cloudflared 的 Docker Hub 版本頁](https://hub.docker.com/r/cloudflare/cloudflared/tags) 查最新的版本號（例如 `2026.11.0`），填進下面的 `<版本號>`。

**不要用 `latest`**：用 `latest` 的話，每次重建容器拿到的版本可能都不一樣。出問題時，你會不知道是哪一版造成的。

**建立 compose.yaml**：

```bash
nano compose.yaml
```
貼上以下內容後存檔：
```yaml
services:
  cloudflared:
    image: cloudflare/cloudflared:<版本號>
    command: tunnel --no-autoupdate run
    environment:
      TUNNEL_TOKEN: ${TUNNEL_TOKEN}
    restart: unless-stopped
    networks:
      - tunnel

networks:
  tunnel:
    external: true   # 1.7 建立的共用 network，各專案的網站容器也會加入
```

**啟動並確認**：

```bash
docker compose up -d
docker compose logs cloudflared
```

**確認**：
- log 裡出現 `Registered tunnel connection`，通常會有好幾行。
- 回到 Cloudflare 的 Tunnel 頁面，狀態變成 **Healthy**。

> 📌 `docker compose` 會自動讀取同一個資料夾裡的 `.env`，把 `${TUNNEL_TOKEN}` 換成真正的值。所以 token 不用寫進 `compose.yaml`。

---

## 3. 加入一個專案

每個專案都照這節做一次。**第一次建議先拿不機密的專案試跑**，把整條路走通、確認登入保護有效之後，再放重要的專案。

下面用一個最簡單的靜態網頁 `pilot` 當範例。

### 3.1 先建登入保護（Access application）

> ⚠️ **順序很重要**：先設好保護，再開放網址。反過來做的話，中間會有一段時間，網站對所有人公開。

路徑：**Zero Trust → Access controls → Applications → Create new application → Self-hosted and private**

| 欄位 | 填什麼 |
|---|---|
| Add public hostname | 子網域填專案名稱（例如 `pilot`），網域選你的網域，**path 留空**（代表整個網址都受保護） |
| Access policies | 加入 `owners`（2.4 建立的那條） |
| Identity providers | 勾選 `One-time PIN` |
| Session Duration | 登入一次後多久要重新登入。網頁會自己在背景呼叫 API 的專案，建議設長一點（例如 1 個月）。否則 session 一過期，背景呼叫拿到的是登入頁，而不是資料，畫面會莫名其妙壞掉 |

按 **Create**。

官方說明：Access 網站**預設拒絕所有人**，只放行符合 Allow 規則的人。

### 3.2 在 server 上放專案

**每個專案一個資料夾**，放在 `/srv/<專案名>/`，裡面通常有：
- `compose.yaml`：容器怎麼跑
- `.env`：這個專案的祕密，權限設 `600`
- `data/`：資料。**容器隨時可以丟掉重建，只有掛出來的資料夾會留下來**

範例：

```bash
sudo mkdir -p /srv/pilot/site
sudo chown -R $USER:$USER /srv/pilot
cd /srv/pilot
echo '<h1>Pilot OK</h1>' > site/index.html
nano compose.yaml
```

```yaml
services:
  web:
    image: nginx:1.27-alpine
    volumes:
      - ./site:/usr/share/nginx/html:ro
    restart: unless-stopped
    networks:
      tunnel:
        aliases:
          - pilot-web   # cloudflared 用這個名字找到它；每個專案取不一樣的名字
    # 沒有 ports:，所以區網和網際網路都連不到，只有 cloudflared 連得到

networks:
  tunnel:
    external: true
```

```bash
docker compose up -d
docker compose ps
```

**確認**：`web` 的狀態是 `running`。

**寫自己專案的 compose 時，記得這幾點**：

| 規則 | 原因 |
|---|---|
| 要讓 Cloudflare 連到的容器，加入 `tunnel` network，並設一個**全機不重複**的 alias（例如 `<專案名>-web`） | 多個專案的服務都叫 `web` 的話，名字會撞在一起 |
| 容器內的程式要綁 `0.0.0.0`，不要綁 `127.0.0.1` | 綁 127.0.0.1 時，只有容器自己連得到，cloudflared 連不進來。服務明明在跑，卻怎樣都連不到 |
| 不寫 `ports:`。真的需要從 Tailscale 直接連，寫成 `"<server 的 Tailscale IP>:8000:8000"` | 寫成 `"8000:8000"` 等於綁 `0.0.0.0`，而且會繞過 ufw（1.6） |
| 資料一律掛到 `./data` 這類資料夾 | 沒掛出來的資料，容器重建後就消失了 |
| image 版本寫死（例如 `nginx:1.27-alpine`），不用 `latest` | 同一份設定每次都要裝出一樣的東西 |
| 祕密放 `.env`，在 compose 裡用 `${變數}` 或 `env_file:` 讀進去 | 祕密不進 `compose.yaml`，也不進 git |
| 改了 `.env` 之後，要用 `docker compose up -d` | `docker compose restart` 不會讀取新的設定 |
| 設定 `TZ: Asia/Taipei`，並確認 image 裡有 `tzdata`（`-slim` 類的 image 常常沒有，要在 Dockerfile 用 `apt-get install -y tzdata` 補上） | 容器預設是 UTC，跟「今天」有關的判斷會差一天。沒有 `tzdata` 時 `TZ` 設了也不會生效，而且不會報錯。設好後在容器裡執行 `date`，確認顯示的是台灣時間 |

### 3.3 把網址接到容器（Published application route）

路徑：**Networking → Tunnels → `homeserver` → Routes → Add route → Published application**

| 欄位 | 填什麼 |
|---|---|
| 子網域 | `pilot`（要跟 3.1 填的一樣） |
| Domain | 你的網域 |
| Path | 留空 |
| Service URL | **`http://pilot-web:80`**，格式是 `http://<3.2 設的 alias>:<容器內的 port>` |

> ⚠️ Service URL **不能寫 `localhost`**。對 cloudflared 容器來說，`localhost` 指的是它自己，不是你的網站容器。這是出現 502 錯誤最常見的原因。

### 3.4 驗收：確認登入保護真的有效

每個專案上線都要做一次。

| # | 怎麼測 | 預期結果 |
|---|---|---|
| 1 | **手機關掉 Wi-Fi、改用 4G**，開啟 `https://pilot.<你的網域>` | 出現 Cloudflare 的登入頁，**看不到網頁內容** |
| 2 | 輸入一個**不在**規則裡的 email | 收不到驗證碼，或被拒絕 |
| 3 | 輸入你的 email，填入信箱收到的驗證碼 | 看到網頁內容 |
| 4 | 開無痕視窗，開啟 `https://pilot.<你的網域>/whatever`（路徑隨便打） | 一樣被擋在登入頁 |
| 5 | 開發機 PowerShell 執行 `curl.exe -sI https://pilot.<你的網域>/` | 狀態碼是 `302`，`location:` 指向 `<team name>.cloudflareaccess.com` |

**5 項全部通過才算完成。**

如果第 1 或第 4 項沒有被擋下來：
1. **先到 3.3 刪掉 route**，讓網站暫時下線。
2. 檢查 3.1 的 hostname 有沒有拼錯，以及有沒有掛上 policy。
3. 修好之後，重做一次本節的 5 項驗收。

> 📌 專案如果有很久才回應的請求（超過約 100 秒），或是串流（SSE），也要實測一次。Cloudflare 等太久沒收到回應時，會回 524 錯誤。

### 3.5 移除一個專案

```bash
cd /srv/<專案名>
docker compose down        # ⚠️ 不要加 -v：-v 會把 volume 裡的資料一起刪掉
```

Cloudflare 上這個專案的 route（3.3）和 Access 網站（3.1）都要刪掉。不要讓已經沒人用的網址繼續掛著。

Tunnel、`owners` 規則和 cloudflared 是共用的，**不要刪**。

---

## 4. 日常維運

| 頻率 | 做什麼 | 指令或位置 |
|---|---|---|
| 每月 | 看要不要重開機（1.8） | `ls /var/run/reboot-required` |
| 每月 | 看硬碟剩多少 | `df -h /` |
| 每月 | 清掉沒在用的舊 image | `docker image prune` |
| 每月 | 用新 image 重建容器，拿到安全性修補（專案程式沒改也要做） | 在各專案資料夾執行 `docker compose pull && docker compose up -d`；自己 build 的專案改用 `docker compose build --pull && docker compose up -d` |
| 有需要時 | 查看容器狀態與 log | `docker compose ps`、`docker compose logs --tail 100 <服務名>` |
| 每季 | 各專案的備份**實際還原一次** | 沒還原過的備份，等於沒有備份 |

**不在 git 裡、要另外保管的東西**：重灌 server 時靠這些還原。

| 東西 | 存哪裡 |
|---|---|
| 各專案的 `.env` | 密碼管理器 |
| Tunnel token | 密碼管理器；遺失的話，可以在 Cloudflare 重新產生 |
| 各專案的 `data/` | 依各專案的備份方式 |
| 本手冊做過的主機設定 | 就是本手冊，照著重做一遍 |

---

## 5. 出問題時

| 症狀 | 常見原因 | 怎麼處理 |
|---|---|---|
| SSH 連不上，顯示 `Permission denied (publickey)` | 金鑰沒放對，或使用者名稱打錯 | 接上螢幕鍵盤登入，檢查 `~/.ssh/authorized_keys` 的內容與權限（資料夾 700、檔案 600） |
| `ssh homeserver` 逾時 | 開發機或 server 的 Tailscale 沒開；key 過期 | 確認開發機的 Tailscale 已連線；接上螢幕執行 `tailscale status`；確認 1.5 有關掉 key expiry |
| 開了 ufw 之後完全連不上 | 當時不是透過 Tailscale 連線；或規則沒加到 | 接上螢幕鍵盤，執行 `sudo ufw disable`，從 1.6 重做 |
| 出現 `permission denied ... docker.sock` | 加入 docker 群組後沒有重新登入 | `exit` 之後重新 `ssh homeserver` |
| cloudflared 的 log 一直重連，或出現認證錯誤 | token 貼錯或多了空白；`.env` 不在同一個資料夾 | 從 Cloudflare 重新複製 token；確認是在 `/srv/cloudflared` 裡執行指令 |
| cloudflared 啟動失敗，顯示 `network tunnel not found` | 還沒建立共用 network | 執行 `docker network create tunnel`（1.7） |
| 網頁出現 502 / Bad gateway | Service URL 寫成 `localhost`；alias 或 port 打錯；容器沒加入 `tunnel` network；程式綁在 127.0.0.1 | 對照 3.2 的規則表與 3.3 |
| 網頁沒登入就看得到 | Access 網站的 hostname 跟 route 對不上；忘了掛 policy | **先刪掉 route**，再修 Access 設定（3.1），修好後重做 3.4 |
| 網域一直沒變成 Active | nameserver 還沒生效，或填錯 | 到原本買網域的網站，確認兩個 nameserver 一字不差；最久等 1–2 天 |
| 收不到一次性密碼 | 沒加 One-time PIN 登入方式；email 不在規則裡；被當成垃圾信 | 檢查 2.3、2.4；看一下垃圾信件匣 |
| 改了 `.env` 卻沒生效 | 用了 `docker compose restart` | 改用 `docker compose up -d`，它會重建容器並讀取新設定 |
| 硬碟滿了 | log 沒設輪替；舊 image 累積太多 | 檢查 1.7 的 `daemon.json`；執行 `docker image prune`；用 `sudo du -sh /srv/* /var/lib/docker` 找出佔空間的地方 |
