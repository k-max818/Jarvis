# Jarvis app (Expo)

One chat app for your phone (Expo Go) and laptop (web browser). It talks to the
Jarvis server on your PC over Tailscale, so it works from anywhere your devices
are signed in to Tailscale.

## 1. Start the server on the PC

From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1 -ShowKey
```

It prints the server URL and the API key. The first time Python listens,
Windows may ask to allow it through the firewall: allow it on **private**
networks only.

## 2. Start the app

```powershell
cd mobile
npm install
$env:REACT_NATIVE_PACKAGER_HOSTNAME = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias Tailscale).IPAddress
npx expo start
```

Setting `REACT_NATIVE_PACKAGER_HOSTNAME` makes the QR code use the PC's
Tailscale address, so the phone loads the app over Tailscale too.

- **Phone:** install Tailscale and Expo Go, turn Tailscale on, then scan the QR code.
- **Laptop (this PC):** press `w`, or open http://localhost:8081.
- **Another laptop on Tailscale:** open `http://<PC Tailscale IP>:8081`.

## 3. First run

Open **Settings** in the app and enter:

- Server URL: `http://<PC Tailscale IP>:8000` (printed by the server script)
- API key: the key printed by the server script
- Model: `qwen3.5:2b`
