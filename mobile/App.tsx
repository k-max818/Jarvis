import { useEffect, useMemo, useRef, useState } from 'react';
import {
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  SafeAreaView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { StatusBar } from 'expo-status-bar';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  AudioPlayer,
  createAudioPlayer,
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
} from 'expo-audio';
import * as Speech from 'expo-speech';
import { File, Paths } from 'expo-file-system';
import { ArrowUp, Mic, Square } from 'lucide-react-native';
import { Glass } from './components/Glass';
import { Colors, margin, minTarget, radius, space, type } from './theme/tokens';
import { useTheme } from './theme/useTheme';

type Msg = { role: 'user' | 'assistant'; content: string };
type Settings = { url: string; apiKey: string; model: string; voice: boolean; voiceId: string };
type Phase = 'idle' | 'listening' | 'transcribing' | 'thinking' | 'speaking';

const SETTINGS_KEY = 'jarvis.settings';
// The PC's private HTTPS address on Tailscale (tailscale serve -> Jarvis on port 8000).
const SERVER_URL = 'https://desktop-967vfan.tail50dc00.ts.net';
// Old default from before HTTPS; saved settings that still use it are moved forward.
const OLD_URLS = ['http://100.125.52.112:8000'];
// When the web app is served by the Jarvis server itself, talk to the same address.
const servedByJarvis =
  Platform.OS === 'web' && typeof location !== 'undefined' && location.port !== '8081';
const DEFAULTS: Settings = {
  url: servedByJarvis ? location.origin : SERVER_URL,
  apiKey: '',
  model: 'qwen3-vl:4b-instruct',
  voice: true,
  voiceId: 'bm_george',
};
// A small model on a laptop CPU can take minutes for a long answer.
const TIMEOUT_MS = 5 * 60 * 1000;
const PHASE_LABEL: Record<Phase, string> = {
  idle: '',
  listening: 'Listening… tap the mic to stop',
  transcribing: 'Transcribing…',
  thinking: 'Thinking…',
  speaking: 'Speaking…',
};

const baseUrl = (s: Settings) => s.url.replace(/\/+$/, '');

// Turn network failures into plain-language messages.
async function call(s: Settings, path: string, init: RequestInit): Promise<Response> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${baseUrl(s)}${path}`, {
      ...init,
      headers: { ...(init.headers as object), Authorization: `Bearer ${s.apiKey}` },
      signal: ctrl.signal,
    });
    if (res.status === 401) throw new Error('Wrong or missing API key. Check Settings.');
    if (!res.ok) throw new Error(`Jarvis had a problem (${res.status}). Try again.`);
    return res;
  } catch (e: any) {
    if (e?.name === 'AbortError') throw new Error('Jarvis took too long to answer.');
    if (e instanceof TypeError) {
      throw new Error("I can't reach the server right now. Is it running and Tailscale on?");
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

async function askJarvis(s: Settings, history: Msg[]): Promise<string> {
  // Goes through Jarvis's brain on the laptop: memory, open/find/summarize, then chat.
  const res = await call(s, '/v1/jarvis/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    // React Native fetch cannot stream response bodies, so ask for one reply.
    body: JSON.stringify({ model: s.model, messages: history, stream: false }),
  });
  const data = await res.json();
  return data?.choices?.[0]?.message?.content ?? '(empty reply)';
}

// Sends a recording to the server's speech-to-text (faster-whisper).
async function transcribe(s: Settings, uri: string): Promise<string> {
  const form = new FormData();
  if (Platform.OS === 'web') {
    const blob = await (await fetch(uri)).blob();
    form.append('file', blob, 'speech.webm');
  } else {
    // Expo's fetch rejects React Native's { uri, name, type } parts
    // ("Unsupported FormDataPart implementation"); expo-file-system's File is a real Blob.
    form.append('file', new File(uri) as unknown as Blob, 'speech.m4a');
  }
  const res = await call(s, '/v1/speech/transcribe', { method: 'POST', body: form });
  return ((await res.json())?.text ?? '').trim();
}

// Jarvis's voice: Kokoro on the server, returned as WAV.
async function synthesize(s: Settings, text: string): Promise<string> {
  const res = await call(s, '/v1/speech/synthesize', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, voice_id: s.voiceId || undefined }),
  });
  if (Platform.OS === 'web') return URL.createObjectURL(await res.blob());
  const file = new File(Paths.cache, `jarvis-${Date.now()}.wav`);
  await file.write(new Uint8Array(await res.arrayBuffer()));
  return file.uri;
}

// Markdown symbols read badly out loud.
const forSpeech = (text: string) =>
  text.replace(/```[\s\S]*?```/g, ' code block ').replace(/[*_#`>|]/g, '').trim();

export default function App() {
  const { scheme, c } = useTheme();
  const styles = useMemo(() => makeStyles(c), [c]);
  const [settings, setSettings] = useState<Settings>(DEFAULTS);
  const [showSettings, setShowSettings] = useState(false);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState('');
  const list = useRef<FlatList<Msg>>(null);
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  const busy = phase === 'transcribing' || phase === 'thinking';

  useEffect(() => {
    AsyncStorage.getItem(SETTINGS_KEY).then((raw) => {
      const saved: Settings = raw ? { ...DEFAULTS, ...JSON.parse(raw) } : DEFAULTS;
      if (OLD_URLS.includes(saved.url) || (servedByJarvis && !raw)) saved.url = DEFAULTS.url;
      setSettings(saved);
      if (!saved.apiKey) setShowSettings(true);
    });
  }, []);

  const saveSettings = async (next = settings) => {
    setSettings(next);
    await AsyncStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  };

  const player = useRef<AudioPlayer | null>(null);
  const stopSpeaking = () => {
    player.current?.remove();
    player.current = null;
    Speech.stop();
    setPhase('idle');
  };

  // The device's built-in voice, used when the server cannot make audio.
  const speakOnDevice = (text: string) =>
    Speech.speak(text, {
      onDone: () => setPhase('idle'),
      onStopped: () => setPhase('idle'),
      onError: () => setPhase('idle'),
    });

  const speak = async (text: string) => {
    if (!settings.voice) return setPhase('idle');
    const spoken = forSpeech(text);
    setPhase('speaking');
    try {
      const uri = await synthesize(settings, spoken);
      const p = createAudioPlayer(uri);
      player.current = p;
      p.addListener('playbackStatusUpdate', (st) => {
        if (st.didJustFinish && player.current === p) stopSpeaking();
      });
      p.play();
    } catch {
      speakOnDevice(spoken);
    }
  };

  const send = async (raw = input) => {
    const text = raw.trim();
    if (!text || busy) return;
    stopSpeaking();
    const history: Msg[] = [...messages, { role: 'user', content: text }];
    setMessages(history);
    setInput('');
    setError('');
    setPhase('thinking');
    try {
      const reply = await askJarvis(settings, history);
      setMessages([...history, { role: 'assistant', content: reply }]);
      speak(reply);
    } catch (e: any) {
      setError(e.message ?? String(e));
      setPhase('idle');
    }
  };

  const toggleMic = async () => {
    setError('');
    try {
      if (phase === 'listening') {
        await recorder.stop();
        // Release the mic so Jarvis's voice plays through the speaker, not the earpiece.
        await setAudioModeAsync({ allowsRecording: false });
        const uri = recorder.uri ?? recorder.getStatus().url;
        if (!uri) throw new Error('The recording was not saved. Try again.');
        setPhase('transcribing');
        const text = await transcribe(settings, uri);
        if (!text) {
          setError("I didn't catch that. Try again.");
          return setPhase('idle');
        }
        setPhase('idle');
        await send(text);
        return;
      }
      stopSpeaking();
      const perm = await requestRecordingPermissionsAsync();
      if (!perm.granted) return setError('Microphone access is off. Allow it in your settings.');
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      await recorder.prepareToRecordAsync();
      recorder.record();
      setPhase('listening');
    } catch (e: any) {
      setError(e?.message ?? String(e));
      setPhase('idle');
    }
  };

  const header = (
    <View style={styles.headerRow}>
      <Text style={styles.title} accessibilityRole="header">
        Jarvis
      </Text>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={showSettings ? 'Close settings' : 'Settings'}
        onPress={() => setShowSettings((v) => !v)}
        style={styles.headerBtn}
      >
        <Text style={styles.headerBtnText}>{showSettings ? 'Done' : 'Settings'}</Text>
      </Pressable>
    </View>
  );
  const status = error || PHASE_LABEL[phase];
  const iconColor = c.labelPrimary;

  return (
    <SafeAreaView style={styles.root}>
      <StatusBar style={scheme === 'dark' ? 'light' : 'dark'} />
      {showSettings ? (
        <>
          {header}
          <View style={styles.settings}>
            <Text style={styles.label}>Server URL</Text>
            <TextInput
              style={styles.field}
              value={settings.url}
              onChangeText={(url) => setSettings({ ...settings, url })}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
            />
            <Text style={styles.label}>API key</Text>
            <TextInput
              style={styles.field}
              value={settings.apiKey}
              onChangeText={(apiKey) => setSettings({ ...settings, apiKey: apiKey.trim() })}
              autoCapitalize="none"
              autoCorrect={false}
              secureTextEntry
            />
            <Text style={styles.label}>Model</Text>
            <TextInput
              style={styles.field}
              value={settings.model}
              onChangeText={(model) => setSettings({ ...settings, model })}
              autoCapitalize="none"
              autoCorrect={false}
            />
            <Pressable
              accessibilityRole="switch"
              accessibilityState={{ checked: settings.voice }}
              style={styles.row}
              onPress={() => setSettings({ ...settings, voice: !settings.voice })}
            >
              <Text style={styles.rowText}>Read replies aloud</Text>
              <Text style={[styles.rowValue, settings.voice && { color: c.success }]}>
                {settings.voice ? 'On' : 'Off'}
              </Text>
            </Pressable>
            <Text style={styles.label}>Jarvis voice (Kokoro voice ID)</Text>
            <TextInput
              style={styles.field}
              value={settings.voiceId}
              onChangeText={(voiceId) => setSettings({ ...settings, voiceId: voiceId.trim() })}
              autoCapitalize="none"
              autoCorrect={false}
              placeholder="bm_george"
              placeholderTextColor={c.labelSecondary}
            />
            <Pressable
              accessibilityRole="button"
              style={styles.primaryBtn}
              onPress={async () => {
                await saveSettings();
                setShowSettings(false);
              }}
            >
              <Text style={styles.primaryText}>Save</Text>
            </Pressable>
          </View>
        </>
      ) : (
        <KeyboardAvoidingView
          style={styles.flex}
          // Expo SDK 58 runs edge-to-edge on Android, so the window no longer resizes for
          // the keyboard by itself; padding keeps the input above it on both platforms.
          behavior={Platform.OS === 'web' ? undefined : 'padding'}
        >
          {/* Content scrolls under the floating glass header and input bar. */}
          <View style={styles.flex}>
            <FlatList
              ref={list}
              style={styles.flex}
              contentContainerStyle={styles.list}
              data={messages}
              keyExtractor={(_, i) => String(i)}
              keyboardShouldPersistTaps="handled"
              onContentSizeChange={() => list.current?.scrollToEnd({ animated: true })}
              ListEmptyComponent={
                <Text style={styles.empty}>Type or tap the mic to talk to Jarvis.</Text>
              }
              renderItem={({ item }) => (
                <View style={[styles.bubble, item.role === 'user' ? styles.user : styles.bot]}>
                  <Text
                    style={[styles.bubbleText, item.role === 'user' && { color: c.onAccent }]}
                    selectable
                  >
                    {item.content}
                  </Text>
                </View>
              )}
            />
            <Glass style={styles.headerGlass}>{header}</Glass>
            <View style={styles.dock} pointerEvents="box-none">
              {!!status && (
                <Glass style={styles.statusPill}>
                  <Text
                    style={[styles.status, !!error && { color: c.danger }]}
                    accessibilityLiveRegion="polite"
                  >
                    {status}
                  </Text>
                </Glass>
              )}
              <Glass style={styles.inputBar}>
                <TextInput
                  style={styles.input}
                  value={input}
                  onChangeText={setInput}
                  placeholder="Ask Jarvis anything…"
                  placeholderTextColor={c.labelSecondary}
                  onSubmitEditing={() => send()}
                  returnKeyType="send"
                  editable={!busy && phase !== 'listening'}
                />
                {phase === 'speaking' ? (
                  <Pressable
                    accessibilityRole="button"
                    accessibilityLabel="Stop speaking"
                    style={styles.roundBtn}
                    onPress={stopSpeaking}
                  >
                    <Square size={16} color={iconColor} fill={iconColor} />
                  </Pressable>
                ) : input.trim() ? (
                  <Pressable
                    accessibilityRole="button"
                    accessibilityLabel="Send"
                    style={[styles.roundBtn, styles.accentBtn, busy && styles.disabled]}
                    onPress={() => send()}
                    disabled={busy}
                  >
                    <ArrowUp size={22} color={c.onAccent} strokeWidth={2.5} />
                  </Pressable>
                ) : (
                  <Pressable
                    accessibilityRole="button"
                    accessibilityLabel={phase === 'listening' ? 'Stop recording' : 'Talk to Jarvis'}
                    style={[
                      styles.roundBtn,
                      phase === 'listening' && { backgroundColor: c.danger },
                      busy && styles.disabled,
                    ]}
                    onPress={toggleMic}
                    disabled={busy}
                  >
                    {phase === 'listening' ? (
                      <Square size={16} color={c.onAccent} fill={c.onAccent} />
                    ) : (
                      <Mic size={22} color={iconColor} />
                    )}
                  </Pressable>
                )}
              </Glass>
            </View>
          </View>
        </KeyboardAvoidingView>
      )}
    </SafeAreaView>
  );
}

const HEADER_H = 64;
const DOCK_H = 110;

function makeStyles(c: Colors) {
  const column = { width: '100%', maxWidth: 720, alignSelf: 'center' } as const;
  return StyleSheet.create({
    root: {
      flex: 1,
      backgroundColor: c.bgPrimary,
      paddingTop: Platform.OS === 'android' ? 32 : 0,
    },
    flex: { flex: 1 },
    headerRow: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      paddingHorizontal: margin.phone,
      minHeight: HEADER_H,
    },
    // Interface layer: floating glass toolbar, inset from the edges.
    headerGlass: {
      position: 'absolute',
      top: space.xs,
      left: space.xs,
      right: space.xs,
      borderRadius: radius.card,
    },
    title: { ...type.title1, color: c.labelPrimary },
    headerBtn: { minHeight: minTarget, justifyContent: 'center', paddingHorizontal: space.xs },
    headerBtnText: { ...type.body, color: c.accent },
    settings: { padding: margin.phone, gap: space.xs, ...column },
    label: { ...type.footnote, color: c.labelSecondary, marginTop: space.xs },
    field: {
      ...type.body,
      backgroundColor: c.bgSecondary,
      color: c.labelPrimary,
      borderRadius: radius.sm,
      borderWidth: 1,
      borderColor: c.glassBorder,
      paddingHorizontal: space.sm,
      minHeight: minTarget,
    },
    row: {
      flexDirection: 'row',
      justifyContent: 'space-between',
      alignItems: 'center',
      backgroundColor: c.bgSecondary,
      borderRadius: radius.sm,
      paddingHorizontal: space.sm,
      minHeight: minTarget,
      marginTop: space.sm,
    },
    rowText: { ...type.body, color: c.labelPrimary },
    rowValue: { ...type.body, color: c.labelSecondary },
    primaryBtn: {
      backgroundColor: c.accent,
      borderRadius: radius.capsule,
      minHeight: minTarget,
      justifyContent: 'center',
      alignItems: 'center',
      marginTop: space.md,
    },
    primaryText: { ...type.headline, color: c.onAccent },
    list: {
      paddingHorizontal: margin.phone,
      paddingTop: HEADER_H + space.md,
      paddingBottom: DOCK_H,
      gap: space.xs,
      ...column,
    },
    empty: { ...type.callout, color: c.labelSecondary, textAlign: 'center', marginTop: space.xxl },
    bubble: {
      borderRadius: radius.bubble,
      paddingHorizontal: space.md,
      paddingVertical: space.sm,
      maxWidth: '85%',
    },
    user: { backgroundColor: c.accent, alignSelf: 'flex-end' },
    bot: { backgroundColor: c.bgSecondary, alignSelf: 'flex-start' },
    bubbleText: { ...type.body, color: c.labelPrimary },
    dock: {
      position: 'absolute',
      left: 0,
      right: 0,
      bottom: 0,
      alignItems: 'center',
      paddingHorizontal: space.sm,
      paddingBottom: space.sm,
      gap: space.xs,
    },
    statusPill: {
      borderRadius: radius.capsule,
      paddingHorizontal: space.md,
      paddingVertical: space.xs,
      maxWidth: '100%',
    },
    status: { ...type.footnote, color: c.labelSecondary, textAlign: 'center' },
    inputBar: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: space.xs,
      padding: space.xxs,
      paddingLeft: space.md,
      borderRadius: radius.capsule,
      ...column,
    },
    input: { ...type.body, flex: 1, color: c.labelPrimary, minHeight: minTarget },
    // Fixed square + center alignment keeps the icon exactly in the middle of the circle.
    roundBtn: {
      width: minTarget,
      height: minTarget,
      borderRadius: minTarget / 2,
      backgroundColor: c.fillPrimary,
      alignItems: 'center',
      justifyContent: 'center',
    },
    accentBtn: { backgroundColor: c.accent },
    disabled: { opacity: 0.5 },
  });
}
