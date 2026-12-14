const paths = {
  studio: 'M3 8h13v12H3z M3 8l1-5 14-1-2 5 M6 3l2 4m3-5 2 4 M16 12l5-3v10l-5-3',
  chevron: 'M5 9l7 7 7-7',
  expand: 'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5',
  text: 'M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8m-8 4h7',
  film: 'M3 4h18v16H3z M7 4v16m10-16v16M3 8h4m-4 4h4m-4 4h4m10-8h4m-4 4h4m-4 4h4',
  switch: 'M4 8h15l-4-4m4 12H4l4 4 M4 16l4-4 m11-4-4 4',
  focus: 'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5 M8 12h8m-4-4v8',
  sliders: 'M3 6h5m5 0h8M3 12h10m5 0h3M3 18h2m5 0h11 M8 3v6m5 0v6M5 15v6',
  prev: 'M17 5l-10 7 10 7z M4 5v14',
  next: 'M7 5l10 7-10 7z M20 5v14',
  play: 'M7 4l13 8-13 8z',
  pause: 'M8 5v14M16 5v14',
  camera: 'M2 6h13v12H2z M15 10l7-4v12l-7-4',
  mic: 'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M5 10v2a7 7 0 0 0 14 0v-2m-7 9v3m-4 0h8',
  edit: 'M4 16L16 4l4 4L8 20H4z M14 6l4 4',
  reset: 'M4 9a8 8 0 1 1 0 6 M4 3v6h6',
  scroll: 'M4 5h11M4 10h8M4 15h7m7-12v15l-3-3m3 3 3-3',
  hand: 'M7 12V7a2 2 0 0 1 4 0v4-7a2 2 0 0 1 4 0v7-4a2 2 0 0 1 4 0v5c0 5-2 9-7 9-3 0-4-2-6-4l-3-4 2-2 3 3',
  wave: 'M2 10v4m4-8v12m4-15v18m4-13v10m4-12v12m4-9v6',
  lines: 'M8 6h13M8 12h13M8 18h10M3 6h1M3 12h1M3 18h1',
  import: 'M12 3v12m-5-5 5 5 5-5 M3 15v6h18v-6',
  plus: 'M12 4v16M4 12h16',
  x: 'M5 5l14 14m0-14L5 19',
};
export function icon(el, name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg'),
    path = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', paths[name] || '');
  svg.append(path);
  el.replaceChildren(svg);
}
export function paintIcons() {
  document.querySelectorAll('i[data-i]').forEach((el) => icon(el, el.dataset.i));
}
