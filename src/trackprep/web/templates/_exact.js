// Exact playback, for checking cues. The small preview of a track is fetched whole, decoded
// once, and played from the very sample asked for. An <audio> element cannot promise that:
// when it seeks it starts from wherever its decoder can, which may be a fraction of a second
// early, and differs between the first seek on a file and later ones.
//
// It can also play a track as its four stems (drums, bass, vocals, other) in step with each
// other, each through its own volume, so any of them can be switched off while it plays.
//
// And it can play a stretch of the track round and round, joined sample to sample, to hear
// whether a loop is worth saving.
const Exact = (() => {
  let ctx = null, nodes = [], buffer = null, loaded = null, pending = null;
  let startedAt = 0, offset = 0, running = false, changed = () => {};
  let stems = null;          // {name: AudioBuffer} of the loaded track, once asked for
  let gains = {}, on = {};   // per stem: its volume node, and whether it is switched on
  let loop = null;           // {a, b} seconds: the stretch going round, while one is set
  let looped = false;        // whether the sources now playing were started inside it
  const OGG = !!document.createElement("audio").canPlayType('audio/ogg; codecs="vorbis"');

  function context() {
    if (!ctx) {
      const Maker = window.AudioContext || window.webkitAudioContext;
      try { ctx = new Maker({sampleRate: 22050}); } catch (e) { ctx = new Maker(); }
    }
    return ctx;
  }
  const decode = data => new Promise((ok, no) => context().decodeAudioData(data, ok, no));
  async function fetched(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(url + " " + r.status);
    return decode(await r.arrayBuffer());
  }
  async function load(id) {  // done when track `id` is decoded and is the one in the player
    if (loaded === id && buffer) return;
    if (pending && pending.id === id) return pending.done;
    pause();
    buffer = null; loaded = null; offset = 0; stems = null; on = {}; loop = null;
    const done = (async () => {
      const decoded = await fetched("/preview/" + id + (OGG ? "" : "?format=wav"));
      if (pending && pending.id === id) { buffer = decoded; loaded = id; pending = null; }
    })();
    pending = {id, done};
    try { await done; } catch (e) { if (pending && pending.id === id) pending = null; throw e; }
  }
  async function loadStems(id, names) {  // the stems of track `id`, decoded and in use from now on
    await load(id);
    if (loaded !== id || stems) return;
    const got = {};
    await Promise.all(names.map(async name => { got[name] = await fetched("/stems/" + id + "/" + name); }));
    if (loaded !== id) return;
    stems = got;
    for (const name of names) on[name] = true;
    if (running) start(time());  // carry on from the same spot, now as stems
    else changed();
  }
  function stopNodes() {
    const old = nodes; nodes = [];
    for (const n of old) { try { n.onended = null; n.stop(); } catch (e) {} }
  }
  function start(at) {
    stopNodes();
    const c = context();
    offset = Math.min(Math.max(0, at), buffer.duration);
    // Playing from anywhere outside the loop lets go of it.
    if (loop && (offset < loop.a - 0.001 || offset >= loop.b)) loop = null;
    looped = !!loop;
    // Every source is told to start at the same moment on the audio clock, a hair ahead, so
    // the stems stay in step with each other to the sample.
    const when = stems ? c.currentTime + 0.03 : c.currentTime;
    const parts = stems ? Object.keys(stems).map(name => [stems[name], name]) : [[buffer, null]];
    const mine = nodes = parts.map(([data, name]) => {
      const source = c.createBufferSource();
      source.buffer = data;
      if (looped) { source.loop = true; source.loopStart = loop.a; source.loopEnd = loop.b; }
      if (name === null) source.connect(c.destination);
      else {
        if (!gains[name]) { gains[name] = c.createGain(); gains[name].connect(c.destination); }
        gains[name].gain.setValueAtTime(on[name] ? 1 : 0, c.currentTime);
        source.connect(gains[name]);
      }
      return source;
    });
    mine[0].onended = () => { if (nodes === mine) { offset = buffer.duration; running = false; nodes = []; changed(); } };
    startedAt = when;
    for (const source of mine) source.start(when, offset);
    running = true;
    changed();
  }
  function time() {
    if (!buffer) return 0;
    if (!running) return offset;
    let t = Math.max(offset, offset + context().currentTime - startedAt);
    if (looped && loop && t >= loop.b) t = loop.a + (t - loop.a) % (loop.b - loop.a);
    return Math.min(buffer.duration, t);
  }
  function pause() {
    if (!running) return;
    offset = time(); running = false; stopNodes(); changed();
  }
  return {
    load, loadStems, pause, time,
    // Call from the tap that starts playback, before anything is awaited: a phone only
    // lets sound start from inside a tap.
    unlock() { context().resume(); },
    async playFrom(id, at) { context().resume(); await load(id); if (loaded === id) start(at); },
    resume() { if (buffer && !running) start(offset >= buffer.duration - 0.05 ? 0 : offset); },
    seek(at) {
      if (!buffer) return;
      if (running) start(at); else { offset = Math.min(Math.max(0, at), buffer.duration); changed(); }
    },
    // Switch one stem on or off. A very short fade, so it does not click.
    setStem(name, play) {
      if (!stems || !(name in stems)) return;
      on[name] = !!play;
      if (gains[name]) gains[name].gain.setTargetAtTime(play ? 1 : 0, context().currentTime, 0.008);
      changed();
    },
    stemOn(name) { return !stems || on[name] !== false; },
    get stemsLoaded() { return !!stems; },
    // Play the stretch from `a` to `b` seconds round and round, from its start.
    setLoop(a, b) {
      if (!buffer || !(b > a)) return;
      loop = {a: Math.max(0, a), b: Math.min(buffer.duration, b)};
      start(loop.a);
    },
    // Make the loop going round longer or shorter (or move it) and carry on playing: from
    // where it is when that is inside the new loop, else from the new loop's start.
    changeLoop(a, b) {
      if (!buffer || !(b > a)) return;
      const t = time();
      loop = {a: Math.max(0, a), b: Math.min(buffer.duration, b)};
      const at = t >= loop.a && t < loop.b ? t : loop.a;
      if (running) start(at); else { offset = at; looped = true; changed(); }
    },
    // Let go of the loop: the track plays on from where it is.
    clearLoop() {
      if (!loop) return;
      const t = time();
      loop = null;
      if (running) start(t); else { looped = false; changed(); }
    },
    get loop() { return loop; },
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
