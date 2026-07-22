// Injected into every page BEFORE page scripts. Hides Xvfb/automation tells.
(() => {
  try { Object.defineProperty(navigator, 'webdriver', { get: () => undefined }); } catch (e) {}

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
})();
