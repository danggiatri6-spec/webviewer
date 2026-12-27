// Decode an image from the host into RGBA pixel data (browser decoder).

// Host mode bound to a LAN address requires ?token= on /assets/*. Since
// <img>/TextureLoader/GLTFLoader cannot send X-WebViewer-Token headers, append
// the token that main.js already stored for this tab.
export function withAssetToken(url) {
  if (!url || /^(blob:|data:)/i.test(url)) return url;
  try {
    const token = new URLSearchParams(location.search).get('token')
      || sessionStorage.getItem('wv_token') || '';
    if (!token) return url;
    const u = new URL(url, location.href);
    if (u.origin !== location.origin) return url;
    if (!u.searchParams.has('token')) u.searchParams.set('token', token);
    return u.pathname + u.search + u.hash;
  } catch (_) {
    return url;
  }
}

export async function loadImagePixels(url) {
  const img = new Image();
  img.decoding = 'async';
  img.src = withAssetToken(url);
  await new Promise((resolve, reject) => {
    if (img.complete && img.naturalWidth > 0) {
      resolve();
      return;
    }
    img.onload = () => resolve();
    img.onerror = () => reject(new Error(`image load failed: ${url}`));
  });
  const canvas = document.createElement('canvas');
  canvas.width = img.naturalWidth;
  canvas.height = img.naturalHeight;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(img, 0, 0);
  const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
  return { width: canvas.width, height: canvas.height, data };
}