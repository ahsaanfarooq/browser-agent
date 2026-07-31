// Injected into every page BEFORE page scripts. Hides Xvfb/automation tells.
(() => {
  // WebRTC IP leak kill-switch: our SOCKS5 relay only proxies TCP (CONNECT), not UDP, so
  // WebRTC's STUN-based ICE gathering bypasses the proxy entirely and leaks the VPS's real
  // public IP via srflx candidates — even with --force-webrtc-ip-handling-policy set, since
  // that flag controls WHICH candidates get gathered, not whether the underlying UDP socket
  // is proxied. Confirmed leaking the real datacenter IP in testing (2026-07-27). Since none
  // of our target sites need WebRTC, just remove the API entirely so no page can ever call it.
  try {
    const block = () => { throw new Error('WebRTC disabled'); };
    for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection',
                         'RTCDataChannel', 'RTCSessionDescription', 'webkitRTCSessionDescription']) {
      try {
        Object.defineProperty(window, name, { get: () => block, configurable: true });
      } catch (e) {}
    }
    if (navigator.mediaDevices) {
      try {
        Object.defineProperty(navigator.mediaDevices, 'getUserMedia', { value: () => Promise.reject(new Error('disabled')) });
      } catch (e) {}
    }
  } catch (e) {}

  try { Object.defineProperty(navigator, 'webdriver', { get: () => false }); } catch (e) {}

  // WebGL vendor/renderer spoof -> looks like real Intel GPU (hides SwiftShader tell)
  const spoof = (proto) => {
    if (!proto) return;
    const orig = proto.getParameter;
    proto.getParameter = function (p) {
      if (p === 37445) return 'Intel Inc.';                      // UNMASKED_VENDOR_WEBGL
      if (p === 37446) return 'Intel(R) Iris(R) Xe Graphics';    // UNMASKED_RENDERER_WEBGL
      return orig.call(this, p);
    };
  };
  try { spoof(window.WebGLRenderingContext && WebGLRenderingContext.prototype); } catch (e) {}
  try { spoof(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype); } catch (e) {}

  // real desktop has a taskbar gap + window chrome; Xvfb doesn't
  try { Object.defineProperty(screen, 'availHeight', { get: () => 1040 }); } catch (e) {}
  try { Object.defineProperty(window, 'outerHeight', { get: () => window.innerHeight + 85 }); } catch (e) {}

  // strip CDP/automation eval globals
  try {
    for (const k of Object.keys(window)) {
      if (k.startsWith('__playwright') || k.startsWith('__pw') || k.startsWith('cdc_')) {
        try { delete window[k]; } catch (e) {}
      }
    }
  } catch (e) {}

  // Make our own defineProperty overrides above look native under Function.prototype.toString
  // (a patched getter/function whose toString doesn't say "[native code]" is itself a bot tell).
  try {
    const nativeToString = Function.prototype.toString;
    const patched = new WeakSet();
    const markNative = (fn, name) => { try { patched.add(fn); } catch (e) {} };
    Function.prototype.toString = function () {
      if (patched.has(this)) return `function ${this.name || ''}() { [native code] }`;
      return nativeToString.call(this);
    };
    markNative(Function.prototype.toString);
  } catch (e) {}

  // Headless/minimal Chrome ships an EMPTY plugins/mimeTypes array — real desktop Chrome always
  // has the built-in PDF viewer plugins. An empty array here is a strong automation signal.
  try {
    const fakePlugins = [
      { name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'Microsoft Edge PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
      { name: 'WebKit built-in PDF', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
    ];
    Object.defineProperty(navigator, 'plugins', { get: () => fakePlugins });
    Object.defineProperty(navigator, 'mimeTypes', { get: () => fakePlugins.map(p => ({ type: 'application/pdf', description: p.description, suffixes: 'pdf' })) });
  } catch (e) {}

  // Real Chrome reports several accepted languages, not just one.
  try { Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] }); } catch (e) {}

  // navigator.permissions.query('notifications') resolves instantly to 'denied' in headless/
  // automated contexts without ever matching Notification.permission — real Chrome keeps them
  // in sync. Mismatch here is a well-known automation tell.
  try {
    const origQuery = window.navigator.permissions && window.navigator.permissions.query;
    if (origQuery) {
      window.navigator.permissions.query = (params) => {
        if (params && params.name === 'notifications') {
          return Promise.resolve({ state: Notification.permission, onchange: null });
        }
        return origQuery(params);
      };
    }
  } catch (e) {}

  // window.chrome exists but automated contexts often lack the runtime sub-object real
  // extensions/APIs populate — some detectors check for its presence.
  try {
    if (!window.chrome) window.chrome = {};
    if (!window.chrome.runtime) window.chrome.runtime = {};
  } catch (e) {}

  // Hardware concurrency / device memory of 0 or missing is another headless tell.
  try { Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 }); } catch (e) {}
  try { Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 }); } catch (e) {}
})();
