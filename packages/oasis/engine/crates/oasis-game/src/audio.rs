use oasis_core::records::{resolve_activator_attachments, ResolvedRecord, ResolvedRecordData};
use oasis_core::vfs::OasisVfs;
use rand_chacha::ChaCha8Rng;
use rand_core::{RngCore, SeedableRng};
use rodio::{Decoder, OutputStream, OutputStreamHandle, Sink, Source};
use std::collections::BTreeMap;
use std::fs::File;
use std::io::{BufReader, Cursor};
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{mpsc, Arc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const AMBIENT_VOLUME_SCALE: f32 = 0.45;

#[derive(Clone)]
struct SoundscapeAsset {
    ambient_path: Option<PathBuf>,
    music_path: Option<PathBuf>,
    volume: f32,
    crossfade_s: f32,
}

#[derive(Clone)]
struct SoundEffectAsset {
    path: PathBuf,
    pitch_jitter: f32,
    max_distance_m: f32,
    volume: f32,
}

struct AudioCatalog {
    soundscapes: BTreeMap<String, SoundscapeAsset>,
    sound_effects: BTreeMap<String, SoundEffectAsset>,
    effects_by_category: BTreeMap<String, Vec<String>>,
    activator_effects: BTreeMap<(String, String), String>,
}

enum AudioCommand {
    Transition(Option<String>),
    Effect {
        sound_id: String,
        source_pos: [f32; 3],
        listener_pos: [f32; 3],
    },
}

pub struct AudioEngine {
    catalog: Arc<AudioCatalog>,
    sender: Option<mpsc::Sender<AudioCommand>>,
    worker: Option<JoinHandle<()>>,
    active_soundscape: Option<String>,
    category_cursor: AtomicUsize,
}

struct OutputDevice {
    _stream: OutputStream,
    handle: OutputStreamHandle,
}

struct FadingSink {
    sink: Sink,
    start_volume: f32,
    current_volume: f32,
    target_volume: f32,
    elapsed_s: f32,
    duration_s: f32,
}

impl FadingSink {
    fn advance(&mut self, dt: f32) -> bool {
        if self.duration_s <= 0.0 {
            return self.target_volume > 0.0;
        }
        self.elapsed_s = (self.elapsed_s + dt).min(self.duration_s);
        let t = self.elapsed_s / self.duration_s;
        self.current_volume = self.start_volume + (self.target_volume - self.start_volume) * t;
        self.sink.set_volume(self.current_volume);
        if self.elapsed_s >= self.duration_s {
            self.current_volume = self.target_volume;
            self.sink.set_volume(self.target_volume);
            if self.target_volume <= 0.0 {
                self.sink.stop();
                return false;
            }
            self.duration_s = 0.0;
        }
        true
    }
}

struct AudioPlayback {
    catalog: Arc<AudioCatalog>,
    output: Option<OutputDevice>,
    background_sinks: Vec<FadingSink>,
    effect_sinks: Vec<Sink>,
    rng: ChaCha8Rng,
}

impl AudioEngine {
    pub fn load(
        vfs: &OasisVfs,
        records: &[ResolvedRecord],
        enable_device: bool,
    ) -> Result<Self, String> {
        let mut soundscapes = BTreeMap::new();
        let mut sound_effects = BTreeMap::new();
        let mut effects_by_category: BTreeMap<String, Vec<String>> = BTreeMap::new();
        let mut activator_effects = BTreeMap::new();

        for record in records.iter().filter(|record| !record.deleted && !record.disabled) {
            match &record.data {
                ResolvedRecordData::Soundscape {
                    ambient_clip_path,
                    music_clip_path,
                    volume,
                    crossfade_s,
                    ..
                } => {
                    let ambient_path = ambient_clip_path
                        .as_deref()
                        .map(|path| resolve_clip(vfs, path, &record.editor_id))
                        .transpose()?;
                    let music_path = music_clip_path
                        .as_deref()
                        .map(|path| resolve_clip(vfs, path, &record.editor_id))
                        .transpose()?;
                    soundscapes.insert(
                        record.editor_id.clone(),
                        SoundscapeAsset {
                            ambient_path,
                            music_path,
                            volume: *volume,
                            crossfade_s: *crossfade_s,
                        },
                    );
                }
                ResolvedRecordData::Sound {
                    clip_path,
                    pitch_jitter,
                    max_distance_m,
                    volume,
                    category,
                    ..
                } => {
                    let asset = SoundEffectAsset {
                        path: resolve_clip(vfs, clip_path, &record.editor_id)?,
                        pitch_jitter: *pitch_jitter,
                        max_distance_m: *max_distance_m,
                        volume: *volume,
                    };
                    effects_by_category
                        .entry(category.clone())
                        .or_default()
                        .push(record.editor_id.clone());
                    sound_effects.insert(record.editor_id.clone(), asset);
                }
                _ => {}
            }
        }

        for record in records.iter().filter(|record| !record.deleted && !record.disabled) {
            let activators = match &record.data {
                ResolvedRecordData::Object { activators, .. }
                | ResolvedRecordData::Item { activators, .. }
                | ResolvedRecordData::Prefab { activators, .. } => activators,
                _ => continue,
            };
            for activator in resolve_activator_attachments(activators, records)? {
                for (event, sound_id) in &activator.sound_effects {
                    activator_effects.insert(
                        (record.editor_id.clone(), event.clone()),
                        sound_id.clone(),
                    );
                }
            }
        }

        let catalog = Arc::new(AudioCatalog {
            soundscapes,
            sound_effects,
            effects_by_category,
            activator_effects,
        });
        let (sender, worker) = if enable_device {
            let (sender, receiver) = mpsc::channel();
            let worker_catalog = Arc::clone(&catalog);
            let worker = thread::Builder::new()
                .name("oasis-audio".to_string())
                .spawn(move || audio_worker(receiver, worker_catalog))
                .map_err(|e| format!("Failed starting Oasis audio worker: {e}"))?;
            (Some(sender), Some(worker))
        } else {
            (None, None)
        };

        Ok(Self {
            catalog,
            sender,
            worker,
            active_soundscape: None,
            category_cursor: AtomicUsize::new(0),
        })
    }

    pub fn transition_to(&mut self, soundscape_id: Option<&str>) -> Result<(), String> {
        if self.active_soundscape.as_deref() == soundscape_id {
            return Ok(());
        }
        if let Some(id) = soundscape_id {
            if !self.catalog.soundscapes.contains_key(id) {
                return Err(format!("Soundscape '{id}' is not loaded"));
            }
        }
        if let Some(sender) = &self.sender {
            sender
                .send(AudioCommand::Transition(soundscape_id.map(str::to_string)))
                .map_err(|e| format!("Failed sending Oasis soundscape transition: {e}"))?;
        }
        self.active_soundscape = soundscape_id.map(str::to_string);
        Ok(())
    }

    pub fn active_soundscape_id(&self) -> Option<&str> {
        self.active_soundscape.as_deref()
    }

    pub fn play_category(
        &self,
        category: &str,
        source_pos: [f32; 3],
        listener_pos: [f32; 3],
    ) -> Result<bool, String> {
        let Some(sound_ids) = self.catalog.effects_by_category.get(category) else {
            return Ok(false);
        };
        if sound_ids.is_empty() {
            return Ok(false);
        }
        let idx = self.category_cursor.fetch_add(1, Ordering::Relaxed) % sound_ids.len();
        self.send_effect(&sound_ids[idx], source_pos, listener_pos)
    }

    pub fn play_activator_effect(
        &self,
        base_editor_id: &str,
        event: &str,
        source_pos: [f32; 3],
        listener_pos: [f32; 3],
    ) -> Result<bool, String> {
        let Some(sound_id) = self
            .catalog
            .activator_effects
            .get(&(base_editor_id.to_string(), event.to_string()))
        else {
            return Ok(false);
        };
        self.send_effect(sound_id, source_pos, listener_pos)
    }

    fn send_effect(
        &self,
        sound_id: &str,
        source_pos: [f32; 3],
        listener_pos: [f32; 3],
    ) -> Result<bool, String> {
        let effect = self
            .catalog
            .sound_effects
            .get(sound_id)
            .ok_or_else(|| format!("SoundEffect '{sound_id}' is not loaded"))?;
        let distance = ((source_pos[0] - listener_pos[0]).powi(2)
            + (source_pos[1] - listener_pos[1]).powi(2)
            + (source_pos[2] - listener_pos[2]).powi(2))
        .sqrt();
        if distance >= effect.max_distance_m || self.sender.is_none() {
            return Ok(false);
        }
        let sender = self.sender.as_ref().expect("checked above");
        sender
            .send(AudioCommand::Effect {
                sound_id: sound_id.to_string(),
                source_pos,
                listener_pos,
            })
            .map_err(|e| format!("Failed sending Oasis sound effect: {e}"))?;
        Ok(true)
    }
}

impl Drop for AudioEngine {
    fn drop(&mut self) {
        self.sender.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

fn audio_worker(receiver: mpsc::Receiver<AudioCommand>, catalog: Arc<AudioCatalog>) {
    let output = match OutputStream::try_default() {
        Ok((stream, handle)) => Some(OutputDevice {
            _stream: stream,
            handle,
        }),
        Err(error) => {
            eprintln!("[oasis-audio] no output device; audio playback disabled: {error}");
            None
        }
    };
    let mut playback = AudioPlayback {
        catalog,
        output,
        background_sinks: Vec::new(),
        effect_sinks: Vec::new(),
        rng: ChaCha8Rng::seed_from_u64(0x0A51_5A),
    };
    let mut last_update = Instant::now();

    loop {
        match receiver.recv_timeout(Duration::from_millis(16)) {
            Ok(AudioCommand::Transition(soundscape_id)) => {
                playback.transition_to(soundscape_id.as_deref());
            }
            Ok(AudioCommand::Effect {
                sound_id,
                source_pos,
                listener_pos,
            }) => playback.play_effect(&sound_id, source_pos, listener_pos),
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
        let now = Instant::now();
        playback.update(now.duration_since(last_update).as_secs_f32());
        last_update = now;
    }
}

#[derive(Clone)]
struct SharedBytes(Arc<[u8]>);

impl AsRef<[u8]> for SharedBytes {
    fn as_ref(&self) -> &[u8] {
        &self.0
    }
}

struct LoopingClipSource {
    bytes: SharedBytes,
    decoder: Decoder<Cursor<SharedBytes>>,
}

impl LoopingClipSource {
    fn new(bytes: SharedBytes) -> Result<Self, rodio::decoder::DecoderError> {
        let decoder = Decoder::new(Cursor::new(bytes.clone()))?;
        Ok(Self { bytes, decoder })
    }
}

impl Iterator for LoopingClipSource {
    type Item = i16;

    fn next(&mut self) -> Option<Self::Item> {
        if let Some(sample) = self.decoder.next() {
            return Some(sample);
        }
        self.decoder = Decoder::new(Cursor::new(self.bytes.clone())).ok()?;
        self.decoder.next()
    }
}

impl Source for LoopingClipSource {
    fn current_frame_len(&self) -> Option<usize> {
        self.decoder.current_frame_len()
    }

    fn channels(&self) -> u16 {
        self.decoder.channels()
    }

    fn sample_rate(&self) -> u32 {
        self.decoder.sample_rate()
    }

    fn total_duration(&self) -> Option<Duration> {
        None
    }
}

impl AudioPlayback {
    fn transition_to(&mut self, soundscape_id: Option<&str>) {
        let target = soundscape_id.and_then(|id| self.catalog.soundscapes.get(id));
        let fade_s = target.map_or(1.0, |soundscape| soundscape.crossfade_s);
        let Some(soundscape) = target else {
            self.fade_out_backgrounds(fade_s);
            return;
        };
        let Some(output) = &self.output else {
            self.background_sinks.clear();
            return;
        };

        let mut new_sinks = Vec::new();
        for (path, volume_scale) in [
            (soundscape.ambient_path.as_ref(), AMBIENT_VOLUME_SCALE),
            (soundscape.music_path.as_ref(), 1.0),
        ] {
            let Some(path) = path else {
                continue;
            };
            let bytes = match std::fs::read(path) {
                Ok(bytes) => SharedBytes(Arc::from(bytes)),
                Err(error) => {
                    eprintln!(
                        "[oasis-audio] failed reading soundscape clip '{}': {error}",
                        path.display()
                    );
                    return;
                }
            };
            let source = match LoopingClipSource::new(bytes) {
                Ok(source) => source,
                Err(error) => {
                    eprintln!(
                        "[oasis-audio] failed decoding soundscape clip '{}': {error}",
                        path.display()
                    );
                    return;
                }
            };
            let sink = match Sink::try_new(&output.handle) {
                Ok(sink) => sink,
                Err(error) => {
                    eprintln!("[oasis-audio] failed creating audio sink: {error}");
                    return;
                }
            };
            let target_volume = soundscape.volume * volume_scale;
            let start_volume = if fade_s > 0.0 { 0.0 } else { target_volume };
            sink.set_volume(start_volume);
            sink.append(source);
            new_sinks.push(FadingSink {
                sink,
                start_volume,
                current_volume: start_volume,
                target_volume,
                elapsed_s: 0.0,
                duration_s: fade_s,
            });
        }

        self.fade_out_backgrounds(fade_s);
        self.background_sinks.extend(new_sinks);
    }

    fn play_effect(&mut self, sound_id: &str, source_pos: [f32; 3], listener_pos: [f32; 3]) {
        let Some(effect) = self.catalog.sound_effects.get(sound_id) else {
            eprintln!("[oasis-audio] SoundEffect '{sound_id}' is not loaded");
            return;
        };
        let distance = ((source_pos[0] - listener_pos[0]).powi(2)
            + (source_pos[1] - listener_pos[1]).powi(2)
            + (source_pos[2] - listener_pos[2]).powi(2))
        .sqrt();
        if distance >= effect.max_distance_m {
            return;
        }
        let Some(output) = &self.output else {
            return;
        };
        let path = effect.path.clone();
        let pitch_jitter = effect.pitch_jitter;
        let volume = effect.volume * (1.0 - distance / effect.max_distance_m).powi(2);
        let file = match File::open(&path) {
            Ok(file) => file,
            Err(error) => {
                eprintln!(
                    "[oasis-audio] failed opening SoundEffect '{sound_id}' clip '{}': {error}",
                    path.display()
                );
                return;
            }
        };
        let source = match Decoder::new(BufReader::new(file)) {
            Ok(source) => source,
            Err(error) => {
                eprintln!(
                    "[oasis-audio] failed decoding SoundEffect '{sound_id}' clip '{}': {error}",
                    path.display()
                );
                return;
            }
        };
        let jitter = self.rng.next_u32() as f32 / u32::MAX as f32 * 2.0 - 1.0;
        let speed = (1.0 + jitter * pitch_jitter).clamp(0.5, 1.5);
        let sink = match Sink::try_new(&output.handle) {
            Ok(sink) => sink,
            Err(error) => {
                eprintln!("[oasis-audio] failed creating audio sink: {error}");
                return;
            }
        };
        sink.set_volume(volume.clamp(0.0, 1.0));
        sink.append(source.speed(speed));
        self.effect_sinks.push(sink);
    }

    fn update(&mut self, dt: f32) {
        self.background_sinks
            .retain_mut(|sink| sink.advance(dt.max(0.0)));
        self.effect_sinks.retain(|sink| !sink.empty());
    }

    fn fade_out_backgrounds(&mut self, duration_s: f32) {
        for sink in &mut self.background_sinks {
            sink.elapsed_s = 0.0;
            sink.duration_s = duration_s;
            sink.start_volume = sink.current_volume;
            sink.target_volume = 0.0;
            if duration_s <= 0.0 {
                sink.current_volume = 0.0;
                sink.sink.stop();
            }
        }
        self.background_sinks
            .retain(|sink| duration_s > 0.0 && sink.current_volume > 0.0);
    }
}

fn resolve_clip(vfs: &OasisVfs, clip_path: &str, record_id: &str) -> Result<PathBuf, String> {
    vfs.resolve(clip_path)?
        .map(|entry| entry.disk_path.clone())
        .ok_or_else(|| format!("Record '{record_id}' references missing audio clip '{clip_path}'"))
}

