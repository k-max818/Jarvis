# Jarvis Desktop

Say **"Hey Jarvis"**, ask a question, and Jarvis answers out loud. Runs on the
laptop next to the Jarvis server and uses it for speech-to-text, chat and the
Kokoro voice.

## Run

1. Start the server (if it is not already running):
   `powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-phone-server.ps1`
2. Start Jarvis Desktop:
   `powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis-desktop.ps1`

It takes about 20 seconds to start. A tray icon appears:

| Color | Meaning |
|---|---|
| Gray | Waiting for "Hey Jarvis" |
| Blue | Listening (after a short chime) |
| Indigo | Thinking |
| Purple | Speaking |
| Red | Error (hover for the message) |

Right-click the icon to **Mute** (stops listening and cuts Jarvis off) or **Quit**.
Jarvis remembers the conversation for 5 minutes, so follow-up questions work.

## Getting to know you, and memory

The first time Jarvis Desktop starts, Jarvis asks a few questions: your name,
what to call you (he says "sir" until you tell him), school, a normal week,
interests, goals, and how long you like answers. Answer after the chime. Say
**skip** to pass on a question or **stop** to finish another time. Say
"Hey Jarvis, get to know me" to answer them again.

He keeps these between sessions, along with anything you ask him to keep:

- "Hey Jarvis, remember that my chem exam is on Friday."
- "Hey Jarvis, forget about the chem exam."
- "Hey Jarvis, what do you know about me?"

Everything is stored only on this laptop, in
`%USERPROFILE%\.openjarvis\jarvis-memory.json` (plain JSON you can read or
edit). Delete the file to make him start over. It is never put in the
repository and is only sent to the local Jarvis server and Ollama. The phone
app shares the same memory and commands (see `mobile/README.md`).

## Open, find and summarize

Jarvis carries these out on the laptop itself (the AI model never decides it
"did" something), then tells you what actually happened:

- "Hey Jarvis, open Chrome and Word." Any app in the Start menu, plus
  Notepad, Calculator, Settings and Paint.
- "Hey Jarvis, open my downloads folder." Desktop, Documents, Downloads,
  Pictures, Music or Videos.
- "Hey Jarvis, go to github.com." Any website by name, or Google, Gmail,
  YouTube, GitHub, ChatGPT, Reddit, Netflix.
- "Hey Jarvis, open my resume." With no app by that name, it opens the newest
  matching document, picture or video in your folders.
- "Hey Jarvis, find my resume PDF." It says what it found and prints the full
  paths in the console.
- "Hey Jarvis, summarize what I copied." Summarizes the text on the clipboard.
- "Hey Jarvis, summarize the file meeting notes." Summarizes a .txt, .md,
  .docx, .pdf or .csv file.

Safety: nothing is changed, moved or deleted. There is no shell. Terminals,
PowerShell, admin tools and uninstallers are refused. Files are searched and
opened only in your own folders (Desktop, Documents, Downloads, Pictures,
Music, Videos, OneDrive), and programs or scripts there are never opened.

## Ask about your screen

Questions that mention the screen or "this" go to the vision model with a
screenshot, for example:

- "Hey Jarvis, what's on my screen?"
- "Hey Jarvis, what does this error mean?"
- "Hey Jarvis, read this for me."

Jarvis says "Let me take a look" and answers when the model is done. That
takes **about 45 seconds** on this laptop's Arc GPU. The screenshot is taken only for
these questions, kept in memory, sent only to Ollama on this PC, and never saved.

`qwen3.5:2b` reads large, clear text well (dialogs, error messages) but can
misread busy screens. A bigger vision model or the GPU makes it faster and
more accurate.

## Tune

- Wakes too easily: `-Threshold 0.7`. Misses you: `-Threshold 0.35`.
- Other voice: `-Voice bm_lewis` (any Kokoro voice ID; British male voices are
  `bm_george`, `bm_lewis`, `bm_fable`, `bm_daniel`).
- See what it hears: `-Console` prints each step instead of using the tray.
- Wrong microphone: `-Mic "Microphone Array"` (any part of its name). By
  default Jarvis uses the Windows default mic, or the first mic that sends sound
  if that one is silent.

## Privacy

Until it hears "Hey Jarvis", audio stays inside the wake word detector
(openWakeWord) on this PC and is not recorded or sent anywhere. After the
wake word, your question is recorded until you stop talking and sent to the
local Jarvis server. Screenshots are only taken for screen questions and only
go to the local Ollama.

## Check it without speaking

`.venv\Scripts\python.exe desktop_agent\selftest.py` has Kokoro say "Hey Jarvis"
and a few other phrases, checks the wake word fires only on the right ones, and
sends one question through transcription and chat. It also checks how open,
find and summarize requests are understood, without opening anything. Add `--vision` to also
check that it reads a test error dialog correctly (about 30 seconds).
