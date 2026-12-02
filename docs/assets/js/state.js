export function get(key, fallback = '') {
  return new URL(location.href).searchParams.get(key) ?? fallback;
}

export function set(updates) {
  const url = new URL(location.href);
  for (const [key, value] of Object.entries(updates)) {
    if (value == null || value === '') url.searchParams.delete(key);
    else url.searchParams.set(key, value);
  }
  history.replaceState(history.state, '', url);
}
