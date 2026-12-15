// 测试环境补丁：较新的 Node（≥ 25）自带实验性的全局 localStorage（未配置存储文件时不可用），
// 会遮住 happy-dom 提供的 localStorage。不可用时换成内存实现
function createMemoryStorage() {
  const data = new Map()
  return {
    get length() { return data.size },
    key: (i) => Array.from(data.keys())[i] ?? null,
    getItem: (k) => (data.has(String(k)) ? data.get(String(k)) : null),
    setItem: (k, v) => { data.set(String(k), String(v)) },
    removeItem: (k) => { data.delete(String(k)) },
    clear: () => { data.clear() }
  }
}

for (const name of ['localStorage', 'sessionStorage']) {
  let usable = false
  try {
    usable = typeof globalThis[name]?.clear === 'function'
  } catch {
    usable = false
  }
  if (!usable) {
    Object.defineProperty(globalThis, name, { value: createMemoryStorage(), configurable: true, writable: true })
  }
}
