# Jarvis Desktop

Say **"Hey Jarvis"**, ask a question, and Jarvis answers out loud. Runs on the
laptop next to the Jarvis server and uses it for speech-to-text, chat and the
Kokoro voice.

## Run

Double-click **Jarvis** on the desktop. It starts the server and Jarvis Desktop without
console windows, or brings the display to the front if Jarvis is already running.
To put the icon there (again):
`powershell -ExecutionPolicy Bypass -File deploy\windows\jarvis.ps1 -Install`
Errors are saved in `%USERPROFILE%\.openjarvis\logs`. Quitting from the tray icon leaves
the server running for the phone.

Or start the two parts by hand, to see their output:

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

The **Jarvis display** opens too: a full-screen page with an orb that moves with
the sound of your voice and Jarvis's, the conversation, the four models, and the
state of the laptop. Click the orb to talk without saying "Hey Jarvis", or
to stop Jarvis talking. You can also type, even while muted. Close it any time;
"Hey Jarvis" or the tray icon's **Open display** brings it to the front again. It is served on
`127.0.0.1:8010`, so only this laptop can open it.

With more monitors connected, each one except the main monitor shows just the orb, filling
the whole screen. They open and close as monitors are plugged in and unplugged, and come
forward on "Hey Jarvis". Close one with Alt+F4; it comes back the next time Jarvis wakes.

Right-click the icon to **Mute** (stops listening and cuts Jarvis off) or **Quit**.
Only one copy runs at a time; starting a second one just tells you the first
is already running.
Jarvis remembers the conversation for 5 minutes, so follow-up questions work.

## Getting to know you, and memory

The first time Jarvis Desktop starts, Jarvis asks a few questions: your name,
what to call you, school, a normal week,
interests, goals, and how long you like answers. Answer after the chime. Say
**skip** to pass on a question or **stop** to finish another time. Say
"Hey Jarvis, get to know me" to answer them again.

He keeps these between sessions, along with anything you ask him to keep:

- "Hey Jarvis, remember that my chem exam is on Friday."
- "Hey Jarvis, forget about the chem exam."
- "Hey Jarvis, what do you know about me?"

Everything is stored only on this laptop, in
`%USERPROFILE%\.openjarvis\jarvis-memory.json` (plain JSON you can read or
edit). Delete the file to make him start over.

To tell him about yourself in your own words, write in
`%USERPROFILE%\.openjarvis\about-me.txt` (`notepad "$env:USERPROFILE\.openjarvis\about-me.txt"`).
He re-reads it before every answer, so no restart is needed. Lines starting
with `#` are ignored. Keep it to about a page: only the first 4000 characters
are used, because the small model gets less accurate with long prompts. It is never put in the
repository and is only sent to the local Jarvis server and Ollama. The phone
app shares the same memory and commands (see `mobile/README.md`).

## Only answer your voice

Say **"Hey Jarvis, learn my voice"** on the laptop and read back the four
sentences he gives you. From then on he checks every request heard by the
laptop microphone (the "Hey Jarvis" plus what you say after it, including a
"yes" to a confirmation). Other voices get a low tone and nothing else; the
console shows each match score.

- Only you can replace it: "learn my voice" and "forget my voice" are
  themselves requests, so they only work once your voice matches.
- Too strict (ignores you)? Start with `-VoiceThreshold 0.4`. Lets others
  through? Try `0.6`. The default 0.5 was set with the synthetic Kokoro
  voices, so tune it with your own voice on this mic.
- `-NoVoiceCheck` answers anyone for one run; deleting
  `%USERPROFILE%\.openjarvis\voiceprint.json` removes it for good.
- It is a filter, not a lock: a recording of you or a very similar voice can
  get through. The phone is not affected; it is protected by your API key.

The model is WeSpeaker's ResNet34 (CC-BY-4.0, Wespeaker on Hugging Face),
kept in `%USERPROFILE%\.openjarvis\models\voxceleb_resnet34_LM.onnx`.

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

## Email and phone calls

Connect accounts once by running this yourself (passwords go into hidden
prompts, are checked, then saved encrypted with Windows DPAPI in
`%USERPROFILE%\.openjarvis\jarvis-accounts.json`):

    .venv\Scripts\python.exe desktop_agent\setup_accounts.py

- **Gmail (read-only):** turn on 2-Step Verification, then create an app
  password named "Jarvis" at https://myaccount.google.com/apppasswords.
  Jarvis opens the mailbox read-only: nothing is marked read, moved, deleted or
  sent. Email text goes only to the local model.
- **Twilio (calls):** sign up at https://www.twilio.com (the trial is free),
  verify your own phone number, get the free trial number, and copy the
  Account SID and Auth Token from https://console.twilio.com. Trial calls
  start with a short Twilio notice and can only reach verified numbers.
- **Who Jarvis may call:** your number plus the approved contacts you add.
  He always asks "Shall I call ...?" and waits for your "yes" before calling a
  contact, and tells them he is an AI assistant calling for you.

Then say or type (on the laptop or the phone app):

- "Hey Jarvis, check my email for apartment listings."
- "Hey Jarvis, any emails from Professor Smith?"
- "Hey Jarvis, look through my email and find me new listings, and call me
  back when you're done." Jarvis works in the background and phones you with
  what he found.
- "Hey Jarvis, call me." / "Hey Jarvis, call mom and tell her I'll be late."

Email searches cover the past week and use Gmail's own search, so the words
you say must appear in the emails.

## Control a window

Jarvis can work in the window that was in front when you said "Hey Jarvis"
(from the phone: the window in front on the laptop). He never touches other
windows or the other monitors, and he uses the keyboard and Windows UI
Automation, so the mouse pointer does not move.

- "Hey Jarvis, type see you at 6."
- "Hey Jarvis, press enter." / "press control plus S" / "press page down"
- "Hey Jarvis, click Save." / "click the search box"
- "Hey Jarvis, scroll down."
- "Hey Jarvis, what can I click?"

For safety he refuses terminals, PowerShell, admin tools, password managers
and the lock screen, and never types into a password box. Clicking anything
like Send, Delete, Buy, Pay, Submit, Close or Sign out, and keys like Alt+F4,
Ctrl+W or Delete, waits until you say **yes**. "Press enter" does not ask, so
check what you typed before sending a chat message that way.

## Ask about your screen

Questions that mention the screen or "this" go to the vision model with a
screenshot, for example:

- "Hey Jarvis, what's on my screen?"
- "Hey Jarvis, what does this error mean?"
- "Hey Jarvis, read this for me."

Jarvis says "Let me take a look" and answers when the model is done. That
takes **about 15 to 35 seconds** on this laptop's Arc GPU. The screenshot is taken only for
these questions, kept in memory, sent only to Ollama on this PC, and never saved.

Jarvis uses `qwen3-vl:4b-instruct` (`ollama pull qwen3-vl:4b-instruct`) for chat
and the screen. It got 20 of 20 on test questions where the older `qwen3.5:2b`
got 16, at about 3 times the wait. To use another model, pass `-Model` to both
`jarvis-phone-server.ps1` and `jarvis-desktop.ps1`.

## Switch models

| Say or type | Model | Cost | Sees your notes about you |
|---|---|---|---|
| "switch to local" | `qwen3-vl:4b-instruct` in Ollama | Free, offline | Yes, on this PC |
| "switch to Claude" | Claude Opus 5.6 | Paid per use | Yes |
| "switch to Nvidia" | Nemotron 3.5 Super | Free trial, limited | No |
| "switch to Lightning" | Nemotron 3.5 Lightning, faster | Free trial, limited | No |

"Next model" steps through the ones that have a key, and "what model are you
using?" tells you. The tray icon's **Model** menu does the same. The choice is
saved and shared by the laptop and the phone.

Keys go in `%USERPROFILE%\.openjarvis\cloud-keys.env`, outside this repository:

```
ANTHROPIC_API_KEY=
NVIDIA_API_KEY=
```

Claude also needs its library: add `--extra inference-cloud` to the `uv sync` command.

Only plain chat uses the chosen model. Screen questions, email and file
summaries always stay on the local model, and those turns are left out of what
cloud models see. NVIDIA's trial terms forbid personal data and let NVIDIA use
what you send to improve its models, so Jarvis withholds your notes and
anything said before you switched; don't say private things to it. If a cloud
model fails, Jarvis says why and the local model answers.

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
local Jarvis server. If you switched to a cloud model, the text of your chat goes to
Anthropic or NVIDIA (see "Switch models"). Screenshots are only taken for screen questions and only
go to the local Ollama. The voiceprint is 256 numbers describing your voice, not
a recording; it never leaves this laptop and is never put in the repository.

## Check it without speaking

`.venv\Scripts\python.exe desktop_agent\selftest.py` has Kokoro say "Hey Jarvis"
and a few other phrases, checks the wake word fires only on the right ones, and
sends one question through transcription and chat. It also checks how open,
find and summarize requests are understood, without opening anything. Add `--vision` to also
check that it reads a test error dialog correctly (about 30 seconds), and
`--window` to type into a small test window it opens for a few seconds.
