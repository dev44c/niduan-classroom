export type FileCategory = 'text' | 'image' | 'video' | 'audio' | 'pdf' | 'unknown'

const TEXT_EXTENSIONS = new Set([
  'txt', 'log', 'json', 'xml', 'yaml', 'yml', 'py', 'js', 'ts', 'tsx', 'jsx',
  'html', 'htm', 'css', 'scss', 'less', 'md', 'csv', 'ini', 'cfg', 'bat',
  'ps1', 'sh', 'bash', 'zsh', 'c', 'cpp', 'h', 'hpp', 'java', 'kt', 'go',
  'rs', 'rb', 'php', 'sql', 'r', 'lua', 'vim', 'toml', 'env', 'gitignore',
  'dockerfile', 'makefile', 'cmake', 'vue', 'svelte', 'conf', 'properties',
  'gradle', 'sbt', 'scala', 'swift', 'dart', 'asm', 'pas', 'pl', 'pm',
  'cxx', 'cc', 'hh', 'hxx', 'cs', 'vb', 'fs', 'fsx', 'clj', 'ex', 'exs',
  'erl', 'hs', 'ml', 'mli', 'tf', 'tfvars', 'proto', 'thrift', 'graphql',
  'reg', 'inf', 'sys', 'cmd',
])

const IMAGE_EXTENSIONS = new Set([
  'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico', 'tiff', 'tif',
])

const VIDEO_EXTENSIONS = new Set(['mp4', 'webm', 'ogg'])

const AUDIO_EXTENSIONS = new Set(['mp3', 'wav', 'ogg', 'aac', 'flac', 'weba', 'm4a'])

const PDF_EXTENSIONS = new Set(['pdf'])

export function getFileExtension(filename: string): string {
  const dot = filename.lastIndexOf('.')
  if (dot < 0) return ''
  return filename.slice(dot + 1).toLowerCase()
}

export function getFileCategory(filename: string): FileCategory {
  const ext = getFileExtension(filename)
  if (!ext) {
    const base = filename.toLowerCase()
    if (['makefile', 'dockerfile', 'license', 'readme', 'changelog', '.gitignore', '.env'].includes(base)) return 'text'
    return 'unknown'
  }
  if (TEXT_EXTENSIONS.has(ext)) return 'text'
  if (IMAGE_EXTENSIONS.has(ext)) return 'image'
  if (VIDEO_EXTENSIONS.has(ext)) return 'video'
  if (AUDIO_EXTENSIONS.has(ext)) return 'audio'
  if (PDF_EXTENSIONS.has(ext)) return 'pdf'
  return 'unknown'
}

const MONACO_LANG_MAP: Record<string, string> = {
  js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript',
  ts: 'typescript', tsx: 'typescript', mts: 'typescript',
  py: 'python', pyw: 'python',
  json: 'json', jsonc: 'json',
  html: 'html', htm: 'html',
  css: 'css', scss: 'scss', less: 'less',
  xml: 'xml', xsl: 'xml', xsd: 'xml', svg: 'xml',
  yaml: 'yaml', yml: 'yaml',
  md: 'markdown', markdown: 'markdown',
  sql: 'sql',
  java: 'java',
  c: 'c', h: 'c',
  cpp: 'cpp', cxx: 'cpp', cc: 'cpp', hpp: 'cpp', hxx: 'cpp', hh: 'cpp',
  cs: 'csharp',
  go: 'go',
  rs: 'rust',
  rb: 'ruby',
  php: 'php',
  swift: 'swift',
  kt: 'kotlin', kts: 'kotlin',
  dart: 'dart',
  lua: 'lua',
  r: 'r',
  sh: 'shell', bash: 'shell', zsh: 'shell',
  bat: 'bat', cmd: 'bat',
  ps1: 'powershell', psm1: 'powershell',
  ini: 'ini', cfg: 'ini', conf: 'ini', properties: 'ini',
  dockerfile: 'dockerfile',
  graphql: 'graphql',
  vue: 'html',
  svelte: 'html',
  tf: 'hcl', tfvars: 'hcl',
  proto: 'protobuf',
  clj: 'clojure',
  scala: 'scala', sbt: 'scala',
  asm: 'mips',
  pas: 'pascal',
  pl: 'perl', pm: 'perl',
  ex: 'elixir', exs: 'elixir',
  erl: 'erlang',
  hs: 'haskell',
  ml: 'fsharp', mli: 'fsharp', fs: 'fsharp', fsx: 'fsharp',
  vb: 'vb',
  toml: 'ini',
}

export function getMonacoLanguage(filename: string): string {
  const ext = getFileExtension(filename)
  if (ext && MONACO_LANG_MAP[ext]) return MONACO_LANG_MAP[ext]
  const base = filename.toLowerCase()
  if (base === 'dockerfile') return 'dockerfile'
  if (base === 'makefile' || base === 'cmake') return 'makefile'
  return 'plaintext'
}

const MIME_MAP: Record<string, string> = {
  jpg: 'image/jpeg', jpeg: 'image/jpeg',
  png: 'image/png', gif: 'image/gif',
  bmp: 'image/bmp', webp: 'image/webp',
  svg: 'image/svg+xml', ico: 'image/x-icon',
  tiff: 'image/tiff', tif: 'image/tiff',
  mp4: 'video/mp4', webm: 'video/webm', ogg: 'video/ogg',
  mp3: 'audio/mpeg', wav: 'audio/wav',
  aac: 'audio/aac', flac: 'audio/flac',
  weba: 'audio/webm', m4a: 'audio/mp4',
  pdf: 'application/pdf',
}

export function getMimeType(filename: string): string {
  const ext = getFileExtension(filename)
  return MIME_MAP[ext] || 'application/octet-stream'
}

export const MAX_PREVIEW_SIZE = 10 * 1024 * 1024
