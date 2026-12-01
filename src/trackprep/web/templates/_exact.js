// Exact playback, for checking cues. The small preview of a track is fetched whole, decoded
// once, and played from the very sample asked for. An <audio> element cannot promise that:
// when it seeks it starts from wherever its decoder can, which may be a fraction of a second
// early, and differs between the first seek on a file and later ones.
const Exact = (() => {
  let ctx = null, node = null, buffer = null, loaded = null, pending = null;
  let startedAt = 0, offset = 0, running = false, changed = () => {};
  const OGG = !!document.createElement("audio").canPlayType('audio/ogg; codecs="vorbis"');

  function context() {
    if (!ctx) {
      const Maker = window.AudioContext || window.webkitAudioContext;
      try { ctx = new Maker({sampleRate: 22050}); } catch (e) { ctx = new Maker(); }
    }
    return ctx;
  }
  async function load(id) {  // done when track `id` is decoded and is the one in the player
    if (loaded === id && buffer) return;
    if (pending && pending.id === id) return pending.done;
    pause();
    buffer = null; loaded = null; offset = 0;
    const done = (async () => {
      const r = await fetch("/preview/" + id + (OGG ? "" : "?format=wav"));
      if (!r.ok) throw new Error("preview " + r.status);
      const data = await r.arrayBuffer();
      const decoded = await new Promise((ok, no) => context().decodeAudioData(data, ok, no));
      if (pending && pending.id === id) { buffer = decoded; loaded = id; pending = null; }
    })();
    pending = {id, done};
    try { await done; } catch (e) { if (pending && pending.id === id) pending = null; throw e; }
  }
  function stopNode() {
    if (!node) return;
    const old = node; node = null;
    try { old.onended = null; old.stop(); } catch (e) {}
  }
  function start(at) {
    stopNode();
    offset = Math.min(Math.max(0, at), buffer.duration);
    const mine = node = context().createBufferSource();
    mine.buffer = buffer;
    mine.connect(context().destination);
    mine.onended = () => { if (node === mine) { offset = buffer.duration; running = false; node = null; changed(); } };
    startedAt = context().currentTime;
    mine.start(0, offset);
    running = true;
    changed();
  }
  function time() {
    if (!buffer) return 0;
    return running ? Math.min(buffer.duration, offset + context().currentTime - startedAt) : offset;
  }
  function pause() {
    if (!running) return;
    offset = time(); running = false; stopNode(); changed();
  }
  return {
    load, pause, time,
    // Call from the tap that starts playback, before anything is awaited: a phone only
    // lets sound start from inside a tap.
    unlock() { context().resume(); },
    async playFrom(id, at) { context().resume(); await load(id); if (loaded === id) start(at); },
    resume() { if (buffer && !running) start(offset >= buffer.duration - 0.05 ? 0 : offset); },
    seek(at) {
      if (!buffer) return;
      if (running) start(at); else { offset = Math.min(Math.max(0, at), buffer.duration); changed(); }
    },
    // The audio clock's own time at which track time `t` is heard, while playing.
    when(t) { return startedAt + (t - offset); },
    get clock() { return context(); },
    get playing() { return running; },
    get loaded() { return loaded; },
    get duration() { return buffer ? buffer.duration : 0; },
    // The decoded samples of the loaded track, for drawing its waveform.
    get samples() { return buffer ? {data: buffer.getChannelData(0), rate: buffer.sampleRate} : null; },
    set onchange(f) { changed = f; },
  };
})();
