# Jarvis app (Expo)

One chat app for your phone and laptop, with voice. The Jarvis server on the PC
serves the app, the API, speech-to-text (faster-whisper) and Jarvis's voice
(Kokoro) from one private HTTPS address on Tailscale.

## Start Jarvis on the PC

From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1 -ShowKey
```

It builds the web app, prints the address
(`https://<this-pc>.<tailnet>.ts.net`) and the API key, then starts the server
on `127.0.0.1:8000`. `tailscale serve` publishes it to your Tailscale devices
only. Nothing listens on the Wi-Fi.

## Use it

- **Phone or laptop:** turn Tailscale on, open the address in the browser,
  enter the API key in Settings. The mic works because the address is HTTPS.
  On the phone, "Add to Home Screen" makes it open like an app.
- **On this PC:** http://127.0.0.1:8000 also works.

## Control the laptop from your phone

Messages from the app go through the same brain as Jarvis Desktop
(`/v1/jarvis/chat`), so from anywhere on Tailscale you can type or say:

- "Find my resume PDF." Jarvis replies with what he found on the laptop.
- "Summarize the file meeting notes." / "Summarize what I copied."
- "Open my downloads folder." Opens it on the laptop's screen.
- "What's on my screen?" Reads the laptop's screen (about 45 seconds).
- "Remember that ..." / "Forget about ...". Shared with Jarvis Desktop.

The same safety rules apply: nothing is changed or deleted, there is no
shell, and only your own folders are searched. The laptop must be on, awake,
signed in and online, with `jarvis-phone-server.ps1` running. Set Windows'
sleep to "Never" when plugged in if you leave it in your dorm.

## Develop the app

```powershell
cd mobile
npm install
npx expo start
```

Scan the QR code with Expo Go, or press `w` for the web dev page on port 8081.
In Expo Go, the server address defaults to the Tailscale HTTPS address.

## Voice

- Talk: tap the mic, speak, tap again.
- Jarvis's voice is Kokoro on the PC (`bm_george` by default). Change the voice
  ID in Settings, for example `bm_lewis` or `am_michael`. If the server cannot
  make audio, the device's built-in voice is used instead.
