const { app, BrowserWindow, Menu, ipcMain, dialog, shell } = require("electron");
const { autoUpdater } = require("electron-updater");
const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const readline = require("readline");

// ── Hot reload (development only)
if (!app.isPackaged) {
  try {
    require('electron-reload')(__dirname, {
      electron: require('electron'),
      hardResetMethod: 'exit'
    });
  } catch (e) {}
}

const PROJECT_ROOT = path.join(__dirname, "..");
const PYTHON_EXE =
  "C:\\Users\\zalim\\AppData\\Local\\Programs\\Python\\Python312\\python.exe";
const MAIN_PY = path.join(PROJECT_ROOT, "main.py");
const IMAGE_CONVERTER_PY = path.join(PROJECT_ROOT, "image_converter.py");
const CSV_MERGER_CLI = path.join(
  PROJECT_ROOT,
  "sentivo_extractor",
  "cli",
  "csv_merger_cli.py"
);
const INVOICE_PDF_CLI = path.join(
  PROJECT_ROOT,
  "sentivo_extractor",
  "cli",
  "invoice_pdf_cli.py"
);
const EXPENSE_PDF_CLI = path.join(
  PROJECT_ROOT,
  "sentivo_extractor",
  "cli",
  "expense_pdf_cli.py"
);
const IMAGE_RESIZER_CLI = path.join(
  PROJECT_ROOT,
  "sentivo_extractor",
  "cli",
  "image_resizer_cli.py"
);
const ROBOTS_SITEMAP_CLI = path.join(
  PROJECT_ROOT,
  "sentivo_extractor",
  "cli",
  "robots_sitemap_cli.py"
);
const IMAGE_EXTS = new Set([".jpg", ".jpeg", ".png", ".webp", ".gif"]);
const APP_CONFIG_PATH = path.join(PROJECT_ROOT, "config.json");
const DEFAULT_MASTER_FOLDER = "D:\\Sentivo Data";

function readAppConfig() {
  try {
    if (fs.existsSync(APP_CONFIG_PATH)) {
      const raw = JSON.parse(fs.readFileSync(APP_CONFIG_PATH, "utf8"));
      if (raw && typeof raw === "object") return raw;
    }
  } catch (_err) {}
  return { master_folder: DEFAULT_MASTER_FOLDER, version: "1.4.0" };
}

function writeAppConfig(cfg) {
  const prev = readAppConfig();
  const merged = { ...prev, ...(cfg && typeof cfg === "object" ? cfg : {}) };
  const next = {
    ...merged,
    master_folder: String(
      merged.master_folder || DEFAULT_MASTER_FOLDER
    ).trim() || DEFAULT_MASTER_FOLDER,
    version: String(merged.version || "1.4.0"),
  };
  // Keep optional secrets if present
  if (merged.zoho_app_password != null) {
    next.zoho_app_password = String(merged.zoho_app_password || "");
  }
  if (merged.resend_api_key != null) {
    next.resend_api_key = String(merged.resend_api_key || "");
  }
  fs.mkdirSync(path.dirname(APP_CONFIG_PATH), { recursive: true });
  fs.writeFileSync(APP_CONFIG_PATH, JSON.stringify(next, null, 2), "utf8");
  try {
    fs.mkdirSync(next.master_folder, { recursive: true });
    fs.writeFileSync(
      path.join(next.master_folder, "config.json"),
      JSON.stringify(next, null, 2),
      "utf8"
    );
  } catch (_err) {}
  return next;
}

function maskZohoPassword(pw) {
  const s = String(pw || "");
  if (!s) return "";
  if (s.length <= 4) return "****";
  return "*".repeat(Math.max(4, s.length - 4)) + s.slice(-4);
}

function maskSecret(value) {
  return maskZohoPassword(value);
}

function getMasterFolder() {
  return readAppConfig().master_folder || DEFAULT_MASTER_FOLDER;
}

function masterPath(...parts) {
  return path.join(getMasterFolder(), ...parts);
}

function ensureMasterStructure(masterFolder) {
  const root = masterFolder || getMasterFolder();
  fs.mkdirSync(root, { recursive: true });
  for (const name of ["leads", "db", "logs", "exports", "uploads"]) {
    fs.mkdirSync(path.join(root, name), { recursive: true });
  }
  return root;
}

function exportsDir() {
  const p = masterPath("exports");
  fs.mkdirSync(p, { recursive: true });
  return p;
}

function uploadsDir() {
  const p = masterPath("uploads");
  fs.mkdirSync(p, { recursive: true });
  return p;
}

function dbDir() {
  const p = masterPath("db");
  fs.mkdirSync(p, { recursive: true });
  return p;
}

/** App invoice/expense JSON still lives under master exports/config area */
const DATA_DIR = () => {
  const p = masterPath("exports", "app-data");
  fs.mkdirSync(p, { recursive: true });
  return p;
};
const CLIENTS_JSON = () => path.join(DATA_DIR(), "clients.json");
const INVOICES_JSON = () => path.join(DATA_DIR(), "invoices.json");
const EXPENSES_JSON = () => path.join(DATA_DIR(), "expenses.json");
const INVOICE_SETTINGS_JSON = () => path.join(DATA_DIR(), "invoice-settings.json");
const DEFAULT_INVOICE_SETTINGS = {
  bankName: "",
  accountName: "",
  sortCode: "",
  accountNumber: "",
  iban: "",
  payoneerLink: "",
  paypalLink: "",
};

/**
 * Bootstrap master folder + migrate legacy DBs/logs (copy only).
 * Returns { master_folder, created, notice }.
 */
function bootstrapMasterDataFolder() {
  const before = fs.existsSync(getMasterFolder());
  if (!fs.existsSync(APP_CONFIG_PATH)) {
    writeAppConfig({
      master_folder: DEFAULT_MASTER_FOLDER,
      version: "1.4.0",
    });
  }
  const master = ensureMasterStructure();
  const created = !before;

  const legacyDirs = [
    path.join(PROJECT_ROOT, "sentivo_extractor", "data"),
    "D:\\Leads",
    path.join(PROJECT_ROOT, "data"),
  ];
  const dbNames = ["crm.db", "outreach_queue.db", "inbound_leads.db"];
  const logNames = [
    "outreach_log.txt",
    "crm_log.txt",
    "retention_log.txt",
    "inbound_log.txt",
    "scheduler_log.txt",
  ];
  for (const legacy of legacyDirs) {
    if (!fs.existsSync(legacy)) continue;
    for (const name of dbNames) {
      const src = path.join(legacy, name);
      const dest = path.join(dbDir(), name);
      try {
        if (fs.existsSync(src) && !fs.existsSync(dest)) {
          fs.copyFileSync(src, dest);
        }
      } catch (_err) {}
    }
    for (const name of logNames) {
      const src = path.join(legacy, name);
      const dest = masterPath("logs", name);
      try {
        if (fs.existsSync(src) && !fs.existsSync(dest)) {
          fs.mkdirSync(path.dirname(dest), { recursive: true });
          fs.copyFileSync(src, dest);
        }
      } catch (_err) {}
    }
  }

  // Also run Python bootstrap for inbound table migration etc.
  try {
    ensurePython();
    const { execFileSync } = require("child_process");
    execFileSync(
      PYTHON_EXE,
      [
        "-c",
        "from sentivo_extractor.config import bootstrap; import json; print(json.dumps(bootstrap()))",
      ],
      {
        cwd: PROJECT_ROOT,
        encoding: "utf8",
        timeout: 20000,
        windowsHide: true,
        env: {
          ...process.env,
          PYTHONPATH: PROJECT_ROOT + path.delimiter + (process.env.PYTHONPATH || ""),
          PYTHONUTF8: "1",
        },
      }
    );
  } catch (_err) {}

  return {
    master_folder: master,
    created,
    notice: created
      ? `Data folder created at ${master}`
      : null,
  };
}

let mainWindow = null;

/** @type {Record<string, { proc: import('child_process').ChildProcess | null, stopped: boolean, meta: Record<string, any> }>} */
const jobs = {
  scraper: { proc: null, stopped: false, meta: {} },
  converter: { proc: null, stopped: false, meta: {} },
  auditor: { proc: null, stopped: false, meta: {} },
  upload: { proc: null, stopped: false, meta: {} },
  merger: { proc: null, stopped: false, meta: {} },
  resizer: { proc: null, stopped: false, meta: {} },
  robots: { proc: null, stopped: false, meta: {} },
  "lead-finder": { proc: null, stopped: false, meta: {} },
  "store-auditor": { proc: null, stopped: false, meta: {} },
  "lead-auditor": { proc: null, stopped: false, meta: {}, looping: false },
  "proposal-generator": { proc: null, stopped: false, meta: {}, looping: false },
  outreach: { proc: null, stopped: false, meta: {} },
  crm: { proc: null, stopped: false, meta: {} },
  retention: { proc: null, stopped: false, meta: {} },
  inbound: { proc: null, stopped: false, meta: {} },
  scheduler: { proc: null, stopped: false, meta: {} },
  documents: { proc: null, stopped: false, meta: {} },
};

/** Max wait for short IPC Python CLIs (list/stats/sync). Long pipelines run in dedicated jobs. */
const PYTHON_IPC_TIMEOUT_MS = 30000;

function resolveAppIcon() {
  const png = path.join(PROJECT_ROOT, "assets", "sentivo icon.png");
  const ico = path.join(PROJECT_ROOT, "assets", "icon.ico");
  if (fs.existsSync(png)) return png;
  if (fs.existsSync(ico)) return ico;
  return undefined;
}

function sendToRenderer(channel, payload) {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send(channel, payload);
  }
}

function ensurePython() {
  if (!fs.existsSync(PYTHON_EXE)) {
    throw new Error(`Python not found: ${PYTHON_EXE}`);
  }
}

function writeSeedCsv(outputFolder, urls) {
  fs.mkdirSync(outputFolder, { recursive: true });
  const csvPath = path.join(outputFolder, "hashim_websites.csv");
  const lines = ["url,type,department"];
  for (const raw of urls) {
    const url = String(raw || "").trim();
    if (!url) continue;
    const escaped = `"${url.replace(/"/g, '""')}"`;
    lines.push(`${escaped},auto,`);
  }
  fs.writeFileSync(csvPath, lines.join("\n") + "\n", "utf8");
  return csvPath;
}

function killJob(jobName) {
  const job = jobs[jobName];
  if (!job || !job.proc || job.proc.killed) {
    if (job) job.proc = null;
    return false;
  }
  const proc = job.proc;
  job.proc = null;
  job.stopped = true;
  try {
    if (process.platform === "win32" && proc.pid) {
      spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
    } else {
      proc.kill("SIGTERM");
    }
  } catch (_err) {
    try {
      proc.kill("SIGKILL");
    } catch (_e) {
      /* ignore */
    }
  }
  return true;
}

function killAllJobs() {
  for (const name of Object.keys(jobs)) {
    killJob(name);
  }
}

function killProcessTree(proc) {
  if (!proc || proc.killed) return;
  try {
    if (process.platform === "win32" && proc.pid) {
      spawn("taskkill", ["/PID", String(proc.pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
    } else {
      proc.kill("SIGTERM");
    }
  } catch (_err) {
    try {
      proc.kill("SIGKILL");
    } catch (_e) {
      /* ignore */
    }
  }
}

/**
 * Attach a hard timeout to a one-shot Python IPC spawn.
 * On timeout: kill the process tree and reject.
 */
function settleWithTimeout(proc, timeoutMs, label, onSettle) {
  let settled = false;
  const timer = setTimeout(() => {
    if (settled) return;
    settled = true;
    killProcessTree(proc);
    onSettle(
      new Error(`${label} timed out after ${Math.round(timeoutMs / 1000)}s`)
    );
  }, timeoutMs);

  return {
    finish(err, value) {
      if (settled) return false;
      settled = true;
      clearTimeout(timer);
      onSettle(err, value);
      return true;
    },
  };
}

function spawnPythonJob({
  jobName,
  args,
  logChannel,
  doneChannel,
  envExtra = {},
  meta = {},
}) {
  ensurePython();
  const job = jobs[jobName];
  if (!job) throw new Error(`Unknown job: ${jobName}`);
  if (job.proc) throw new Error(`A ${jobName} job is already running.`);

  const env = { ...process.env, ...envExtra };
  env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
  env.PYTHONUTF8 = "1";

  job.stopped = false;
  job.meta = { ...meta };

  sendToRenderer(logChannel, `[INFO] CMD: ${PYTHON_EXE} ${args.join(" ")}`);

  const proc = spawn(PYTHON_EXE, args, {
    cwd: PROJECT_ROOT,
    env,
    windowsHide: true,
  });
  job.proc = proc;

  const emitLines = (stream) => {
    const rl = readline.createInterface({ input: stream, crlfDelay: Infinity });
    rl.on("line", (line) => {
      sendToRenderer(logChannel, line);
      const reportMatch = String(line).match(/Report:\s*(.+)$/i);
      if (reportMatch) job.meta.reportPath = reportMatch[1].trim();
      const outMatch = String(line).match(/Output Path:\s*(.+)$/i);
      if (outMatch) job.meta.outputPath = outMatch[1].trim();
    });
  };
  if (proc.stdout) emitLines(proc.stdout);
  if (proc.stderr) emitLines(proc.stderr);

  proc.on("error", (err) => {
    sendToRenderer(logChannel, `[ERROR] Failed to start Python: ${err.message}`);
    job.proc = null;
    sendToRenderer(doneChannel, {
      code: -1,
      stopped: false,
      error: err.message,
      ...job.meta,
    });
  });

  proc.on("close", (code) => {
    const wasStopped = job.stopped;
    job.proc = null;
    job.stopped = false;
    sendToRenderer(doneChannel, {
      code: code == null ? -1 : code,
      stopped: wasStopped,
      ...job.meta,
    });
  });

  return { ok: true, pid: proc.pid, ...job.meta };
}

function spawnPythonJobWithStdin({
  jobName,
  args,
  stdinPayload,
  logChannel,
  doneChannel,
  meta = {},
}) {
  ensurePython();
  const job = jobs[jobName];
  if (!job) throw new Error(`Unknown job: ${jobName}`);
  if (job.proc) throw new Error(`A ${jobName} job is already running.`);

  const env = { ...process.env };
  env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
  env.PYTHONUTF8 = "1";

  job.stopped = false;
  job.meta = { ...meta };

  sendToRenderer(logChannel, `[INFO] CMD: ${PYTHON_EXE} ${args.join(" ")}`);

  const proc = spawn(PYTHON_EXE, args, {
    cwd: PROJECT_ROOT,
    env,
    windowsHide: true,
  });
  job.proc = proc;

  const emitLines = (stream) => {
    const rl = readline.createInterface({ input: stream, crlfDelay: Infinity });
    rl.on("line", (line) => {
      const text = String(line);
      if (text.startsWith("<<<RESULT>>>")) {
        try {
          const result = JSON.parse(text.slice("<<<RESULT>>>".length));
          job.meta.result = result;
          if (result && result.output_path) {
            job.meta.outputPath = result.output_path;
          }
        } catch (_err) {
          /* ignore parse errors */
        }
        return;
      }
      sendToRenderer(logChannel, text);
      const outMatch = text.match(/Output Path:\s*(.+)$/i);
      if (outMatch) job.meta.outputPath = outMatch[1].trim();
    });
  };
  if (proc.stdout) emitLines(proc.stdout);
  if (proc.stderr) emitLines(proc.stderr);

  proc.on("error", (err) => {
    sendToRenderer(logChannel, `[ERROR] Failed to start Python: ${err.message}`);
    job.proc = null;
    sendToRenderer(doneChannel, {
      code: -1,
      stopped: false,
      error: err.message,
      ...job.meta,
    });
  });

  proc.on("close", (code) => {
    const wasStopped = job.stopped;
    job.proc = null;
    job.stopped = false;
    sendToRenderer(doneChannel, {
      code: code == null ? -1 : code,
      stopped: wasStopped,
      ...job.meta,
    });
  });

  try {
    proc.stdin.write(JSON.stringify(stdinPayload || {}));
    proc.stdin.end();
  } catch (err) {
    sendToRenderer(
      logChannel,
      `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
    );
  }

  return { ok: true, pid: proc.pid, ...job.meta };
}

function runPythonJson(scriptPath, payload) {
  ensurePython();
  if (!fs.existsSync(scriptPath)) {
    return Promise.reject(new Error(`Script not found: ${scriptPath}`));
  }
  return new Promise((resolve, reject) => {
    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";
    const proc = spawn(PYTHON_EXE, [scriptPath], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    let stdout = "";
    let stderr = "";
    proc.stdout.on("data", (chunk) => {
      stdout += String(chunk);
    });
    proc.stderr.on("data", (chunk) => {
      stderr += String(chunk);
    });
    proc.on("error", (err) => reject(err));
    proc.on("close", (code) => {
      const lines = stdout
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean);
      let parsed = null;
      for (let i = lines.length - 1; i >= 0; i -= 1) {
        const line = lines[i];
        const jsonText = line.startsWith("<<<RESULT>>>")
          ? line.slice("<<<RESULT>>>".length)
          : line.startsWith("{")
            ? line
            : "";
        if (!jsonText) continue;
        try {
          parsed = JSON.parse(jsonText);
          break;
        } catch (_err) {
          /* keep looking */
        }
      }
      if (parsed) {
        resolve(parsed);
        return;
      }
      reject(
        new Error(
          stderr.trim() ||
            stdout.trim() ||
            `Python exited with code ${code == null ? -1 : code}`
        )
      );
    });
    try {
      proc.stdin.write(JSON.stringify(payload || {}));
      proc.stdin.end();
    } catch (err) {
      reject(err);
    }
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1200,
    height: 800,
    minWidth: 900,
    minHeight: 600,
    icon: resolveAppIcon(),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.setMenuBarVisibility(false);
  mainWindow.loadFile(path.join(__dirname, "renderer", "index.html"));
  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  // F5 to reload renderer
  const { globalShortcut } = require("electron");
  globalShortcut.register("F5", () => {
    if (mainWindow) mainWindow.reload();
  });
  globalShortcut.register("CommandOrControl+Shift+I", () => {
    if (mainWindow) mainWindow.webContents.toggleDevTools();
  });
}

function safeHandle(channel, handler) {
  try {
    ipcMain.removeHandler(channel);
  } catch (_err) {}
  ipcMain.handle(channel, handler);
}

function registerIpc() {
  // Zoho password — register first (reload-safe) so Settings always works
  safeHandle("settings:setZohoPassword", async (_event, payload = {}) => {
    try {
      const password = String(
        (payload && typeof payload === "object"
          ? payload.password || payload.zoho_app_password
          : payload) || ""
      ).trim();
      if (!password) {
        return { success: false, ok: false, error: "Zoho app password cannot be empty." };
      }
      // Write to project config + master folder config (D:\Sentivo Data\config.json)
      writeAppConfig({
        ...readAppConfig(),
        zoho_app_password: password,
      });
      const masterCfg = path.join(getMasterFolder(), "config.json");
      try {
        let master = {};
        if (fs.existsSync(masterCfg)) {
          master = JSON.parse(fs.readFileSync(masterCfg, "utf8") || "{}") || {};
        }
        master.zoho_app_password = password;
        master.master_folder = master.master_folder || getMasterFolder();
        master.version = master.version || readAppConfig().version || "1.4.0";
        fs.mkdirSync(path.dirname(masterCfg), { recursive: true });
        fs.writeFileSync(masterCfg, JSON.stringify(master, null, 2), "utf8");
      } catch (_err) {}
      return {
        success: true,
        ok: true,
        saved: true,
        masked: maskZohoPassword(password),
      };
    } catch (err) {
      return {
        success: false,
        ok: false,
        error: err && err.message ? err.message : String(err),
      };
    }
  });

  safeHandle("settings:getZohoPassword", async () => {
    try {
      // Prefer master folder config, fall back to project config
      let pw = "";
      const masterCfg = path.join(getMasterFolder(), "config.json");
      if (fs.existsSync(masterCfg)) {
        try {
          const cfg = JSON.parse(fs.readFileSync(masterCfg, "utf8") || "{}") || {};
          pw = String(cfg.zoho_app_password || "");
        } catch (_err) {}
      }
      if (!pw) {
        pw = String(readAppConfig().zoho_app_password || "");
      }
      return {
        success: true,
        ok: true,
        set: Boolean(pw),
        masked: maskZohoPassword(pw),
        // Raw only for internal sync — UI uses masked; keep empty for security in UI
        password: "",
      };
    } catch (_err) {
      return { success: false, ok: false, set: false, masked: "", password: "" };
    }
  });

  safeHandle("settings:setResendApiKey", async (_event, payload = {}) => {
    try {
      const apiKey = String(
        (payload && typeof payload === "object"
          ? payload.apiKey || payload.resend_api_key || payload.key
          : payload) || ""
      ).trim();
      if (!apiKey) {
        return { success: false, ok: false, error: "Resend API key cannot be empty." };
      }
      writeAppConfig({
        ...readAppConfig(),
        resend_api_key: apiKey,
      });
      const masterCfg = path.join(getMasterFolder(), "config.json");
      try {
        let master = {};
        if (fs.existsSync(masterCfg)) {
          master = JSON.parse(fs.readFileSync(masterCfg, "utf8") || "{}") || {};
        }
        master.resend_api_key = apiKey;
        master.master_folder = master.master_folder || getMasterFolder();
        master.version = master.version || readAppConfig().version || "1.4.0";
        fs.mkdirSync(path.dirname(masterCfg), { recursive: true });
        fs.writeFileSync(masterCfg, JSON.stringify(master, null, 2), "utf8");
      } catch (_err) {}
      return {
        success: true,
        ok: true,
        saved: true,
        masked: maskSecret(apiKey),
      };
    } catch (err) {
      return {
        success: false,
        ok: false,
        error: err && err.message ? err.message : String(err),
      };
    }
  });

  safeHandle("settings:getResendApiKey", async () => {
    try {
      let key = "";
      const masterCfg = path.join(getMasterFolder(), "config.json");
      if (fs.existsSync(masterCfg)) {
        try {
          const cfg = JSON.parse(fs.readFileSync(masterCfg, "utf8") || "{}") || {};
          key = String(cfg.resend_api_key || "");
        } catch (_err) {}
      }
      if (!key) {
        key = String(readAppConfig().resend_api_key || "");
      }
      return {
        success: true,
        ok: true,
        set: Boolean(key),
        masked: maskSecret(key),
        apiKey: "",
      };
    } catch (_err) {
      return { success: false, ok: false, set: false, masked: "", apiKey: "" };
    }
  });

  ipcMain.handle("browse-folder", async () => {
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      properties: ["openDirectory", "createDirectory"],
    });
    if (result.canceled || !result.filePaths.length) return null;
    return result.filePaths[0];
  });

  ipcMain.handle("browse-file", async (_event, options = {}) => {
    const filters = Array.isArray(options.filters) && options.filters.length
      ? options.filters
      : [
          { name: "Spreadsheets", extensions: ["csv", "xlsx", "xls"] },
          { name: "All Files", extensions: ["*"] },
        ];
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      properties: ["openFile"],
      filters,
    });
    if (result.canceled || !result.filePaths.length) return null;
    return result.filePaths[0];
  });

  ipcMain.handle("save-file", async (_event, options = {}) => {
    const result = await dialog.showSaveDialog(mainWindow || undefined, {
      title: options.title || "Save file",
      defaultPath: options.defaultPath || undefined,
      filters: options.filters || [{ name: "All Files", extensions: ["*"] }],
    });
    if (result.canceled || !result.filePath) return null;
    return result.filePath;
  });

  ipcMain.handle("open-path", async (_event, targetPath) => {
    const p = String(targetPath || "").trim();
    if (!p || !fs.existsSync(p)) {
      return { ok: false, error: "Path not found" };
    }
    const err = await shell.openPath(p);
    return { ok: !err, error: err || "" };
  });

  ipcMain.handle("copy-file", async (_event, { source, destination } = {}) => {
    const src = String(source || "").trim();
    const dest = String(destination || "").trim();
    if (!src || !fs.existsSync(src)) throw new Error("Source file not found.");
    if (!dest) throw new Error("Destination path required.");
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(src, dest);
    return { ok: true, path: dest };
  });

  ipcMain.handle("stop-scraper", async () => ({ ok: killJob("scraper") }));
  ipcMain.handle("stop-converter", async () => ({ ok: killJob("converter") }));
  ipcMain.handle("stop-auditor", async () => ({ ok: killJob("auditor") }));
  ipcMain.handle("stop-upload", async () => ({ ok: killJob("upload") }));
  ipcMain.handle("image-resizer:stop", async () => ({ ok: killJob("resizer") }));

  function collectImagesFromFolder(folderPath) {
    const root = String(folderPath || "").trim();
    if (!root || !fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
      return [];
    }
    const out = [];
    for (const name of fs.readdirSync(root)) {
      const full = path.join(root, name);
      try {
        if (!fs.statSync(full).isFile()) continue;
      } catch (_err) {
        continue;
      }
      if (IMAGE_EXTS.has(path.extname(full).toLowerCase())) {
        out.push(full);
      }
    }
    out.sort((a, b) => a.localeCompare(b));
    return out;
  }

  ipcMain.handle("image-resizer:select-folder", async () => {
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      properties: ["openDirectory"],
    });
    if (result.canceled || !result.filePaths.length) {
      return { folder: null, files: [] };
    }
    const folder = result.filePaths[0];
    const files = collectImagesFromFolder(folder);
    return { folder, files };
  });

  ipcMain.handle("image-resizer:select-files", async () => {
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      properties: ["openFile", "multiSelections"],
      filters: [
        {
          name: "Images",
          extensions: ["jpg", "jpeg", "png", "webp", "gif"],
        },
      ],
    });
    if (result.canceled || !result.filePaths.length) {
      return { files: [] };
    }
    const files = result.filePaths.filter((p) =>
      IMAGE_EXTS.has(path.extname(p).toLowerCase())
    );
    return { files };
  });

  ipcMain.handle("image-resizer:open-folder", async (_event, folderPath) => {
    const p = String(folderPath || "").trim();
    if (!p) return { ok: false, error: "Folder path required" };
    fs.mkdirSync(p, { recursive: true });
    if (!fs.existsSync(p)) return { ok: false, error: "Folder not found" };
    const err = await shell.openPath(p);
    return { ok: !err, error: err || "" };
  });

  ipcMain.handle("image-resizer:start", async (_event, config = {}) => {
    if (!fs.existsSync(IMAGE_RESIZER_CLI)) {
      throw new Error(`image_resizer_cli.py not found: ${IMAGE_RESIZER_CLI}`);
    }
    const files = Array.isArray(config.files) ? config.files.filter(Boolean) : [];
    if (!files.length) throw new Error("Select at least one image.");
    let outputFolder = String(config.output_folder || config.outputFolder || "").trim();
    if (!outputFolder) outputFolder = exportsDir();

    ensurePython();
    const job = jobs.resizer;
    if (job.proc) throw new Error("A resizer job is already running.");

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    job.stopped = false;
    job.meta = { outputPath: outputFolder, total: files.length };

    sendToRenderer(
      "image-resizer:log-line",
      `[INFO] CMD: ${PYTHON_EXE} ${IMAGE_RESIZER_CLI}`
    );

    const proc = spawn(PYTHON_EXE, [IMAGE_RESIZER_CLI], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const handleLine = (line) => {
      const text = String(line || "").trim();
      if (!text) return;
      try {
        const evt = JSON.parse(text);
        if (evt && typeof evt === "object" && evt.type) {
          if (evt.type === "progress") {
            sendToRenderer("image-resizer:progress", evt);
            if (evt.size && !evt.failed) {
              sendToRenderer(
                "image-resizer:log-line",
                `[INFO] ✓ ${evt.file} → ${evt.size} (${evt.kb || 0}KB)`
              );
            }
            return;
          }
          if (evt.type === "error") {
            sendToRenderer("image-resizer:progress", evt);
            sendToRenderer(
              "image-resizer:log-line",
              `[ERROR] ${evt.file ? evt.file + ": " : ""}${evt.error || "Unknown error"}`
            );
            return;
          }
          if (evt.type === "done") {
            job.meta.outputPath = evt.output_folder || outputFolder;
            job.meta.total = evt.total;
            job.meta.ok = evt.ok;
            sendToRenderer("image-resizer:progress", evt);
            sendToRenderer(
              "image-resizer:log-line",
              `[INFO] Done. ${evt.ok || 0}/${evt.total || 0} resized → ${evt.output_folder || outputFolder}`
            );
            return;
          }
        }
      } catch (_err) {
        /* not JSON — forward as log */
      }
      sendToRenderer("image-resizer:log-line", text);
    };

    const emitLines = (stream) => {
      const rl = readline.createInterface({ input: stream, crlfDelay: Infinity });
      rl.on("line", handleLine);
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      sendToRenderer(
        "image-resizer:log-line",
        `[ERROR] Failed to start Python: ${err.message}`
      );
      job.proc = null;
      sendToRenderer("image-resizer:done", {
        code: -1,
        stopped: false,
        error: err.message,
        ...job.meta,
      });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      sendToRenderer("image-resizer:done", {
        code: code == null ? -1 : code,
        stopped: wasStopped,
        ...job.meta,
      });
    });

    const payload = {
      files,
      mode: String(config.mode || "dimensions"),
      width: Number(config.width) || 0,
      height: Number(config.height) || 0,
      percentage: Number(config.percentage) || 100,
      max_side: Number(config.max_side || config.maxSide) || 0,
      maintain_aspect:
        config.maintain_aspect !== undefined
          ? Boolean(config.maintain_aspect)
          : Boolean(config.maintainAspect !== false),
      output_format: String(config.output_format || config.outputFormat || "same"),
      quality: Number(config.quality) || 85,
      output_folder: outputFolder,
    };

    try {
      proc.stdin.write(JSON.stringify(payload));
      proc.stdin.end();
    } catch (err) {
      sendToRenderer(
        "image-resizer:log-line",
        `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
      );
    }

    return { ok: true, pid: proc.pid, outputPath: outputFolder, total: files.length };
  });

  ipcMain.handle("robots-sitemap:stop", async () => ({ ok: killJob("robots") }));

  ipcMain.handle("robots-sitemap:check", async (_event, config = {}) => {
    if (!fs.existsSync(ROBOTS_SITEMAP_CLI)) {
      throw new Error(`robots_sitemap_cli.py not found: ${ROBOTS_SITEMAP_CLI}`);
    }
    const url = String(config.url || "").trim();
    if (!url) throw new Error("Store URL is required.");

    ensurePython();
    const job = jobs.robots;
    if (job.proc) throw new Error("A robots/sitemap check is already running.");

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    job.stopped = false;
    job.meta = { url };

    sendToRenderer(
      "robots-sitemap:log-line",
      `[INFO] CMD: ${PYTHON_EXE} ${ROBOTS_SITEMAP_CLI}`
    );

    const proc = spawn(PYTHON_EXE, [ROBOTS_SITEMAP_CLI], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const handleLine = (line) => {
      const text = String(line || "").trim();
      if (!text) return;
      try {
        const evt = JSON.parse(text);
        if (evt && typeof evt === "object" && evt.type) {
          if (evt.type === "log") {
            const level = String(evt.level || "INFO").toUpperCase();
            sendToRenderer(
              "robots-sitemap:log-line",
              `[${level}] ${evt.message || ""}`
            );
            return;
          }
          if (evt.type === "error") {
            sendToRenderer(
              "robots-sitemap:log-line",
              `[ERROR] ${evt.error || "Unknown error"}`
            );
            sendToRenderer("robots-sitemap:event", evt);
            return;
          }
          sendToRenderer("robots-sitemap:event", evt);
          return;
        }
      } catch (_err) {
        /* not JSON */
      }
      sendToRenderer("robots-sitemap:log-line", text);
    };

    const emitLines = (stream) => {
      const rl = readline.createInterface({ input: stream, crlfDelay: Infinity });
      rl.on("line", handleLine);
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      sendToRenderer(
        "robots-sitemap:log-line",
        `[ERROR] Failed to start Python: ${err.message}`
      );
      job.proc = null;
      sendToRenderer("robots-sitemap:done", {
        code: -1,
        stopped: false,
        error: err.message,
        ...job.meta,
      });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      sendToRenderer("robots-sitemap:done", {
        code: code == null ? -1 : code,
        stopped: wasStopped,
        ...job.meta,
      });
    });

    try {
      proc.stdin.write(JSON.stringify({ url }));
      proc.stdin.end();
    } catch (err) {
      sendToRenderer(
        "robots-sitemap:log-line",
        `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
      );
    }

    return { ok: true, pid: proc.pid, url };
  });

  ipcMain.handle("robots-sitemap:export-csv", async (_event, payload = {}) => {
    const rows = Array.isArray(payload.rows) ? payload.rows : [];
    if (!rows.length) throw new Error("No results to export.");
    const EXPORTS_DIR = exportsDir();
    const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    const outPath = path.join(EXPORTS_DIR, `sitemap-check-${stamp}.csv`);
    const escape = (v) => {
      const s = String(v == null ? "" : v);
      if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
      return s;
    };
    const lines = ["url,status"];
    for (const row of rows) {
      lines.push(`${escape(row.url)},${escape(row.status)}`);
    }
    fs.writeFileSync(outPath, lines.join("\n") + "\n", "utf8");
    await shell.openPath(outPath);
    return { ok: true, path: outPath };
  });

  ipcMain.handle("run-scraper", async (_event, config = {}) => {
    const urls = Array.isArray(config.urls) ? config.urls : [];
    let outputFolder = String(config.outputFolder || "").trim();
    if (!urls.length) throw new Error("No seed URLs provided.");
    if (!outputFolder) outputFolder = exportsDir();
    if (!fs.existsSync(MAIN_PY)) throw new Error(`main.py not found: ${MAIN_PY}`);

    const csvPath = writeSeedCsv(outputFolder, urls);
    const mode = String(config.mode || "");
    const isLite = /lite/i.test(mode);
    const maxRaw = String(config.maxProducts ?? "").trim();
    const maxProducts = maxRaw === "" ? "0" : maxRaw;
    const freshStart = Boolean(config.freshStart);
    const customVendor = String(config.customVendor || "").trim();
    const proxyUrl = String(config.proxyUrl || "").trim();

    const args = [
      MAIN_PY,
      "extract",
      "--input",
      csvPath,
      "--output",
      outputFolder,
      "--overwrite",
      freshStart ? "true" : "false",
      "--max-products-per-domain",
      maxProducts,
    ];
    if (isLite) {
      args.push("--pilot", "true", "--pilot-size-per-domain", "20");
    }
    if (customVendor) {
      args.push("--vendor", customVendor);
    }

    const envExtra = {};
    if (proxyUrl) envExtra.SENTIVO_HTTP_PROXY = proxyUrl;

    sendToRenderer("log-line", `[INFO] Seed CSV: ${csvPath}`);
    return spawnPythonJob({
      jobName: "scraper",
      args,
      logChannel: "log-line",
      doneChannel: "scraper-done",
      envExtra,
      meta: { csvPath, outputPath: outputFolder },
    });
  });

  ipcMain.handle("run-converter", async (_event, config = {}) => {
    const inputFolder = String(config.inputFolder || "").trim();
    let outputFolder = String(config.outputFolder || "").trim();
    const format = String(config.format || "WEBP").trim();
    const quality = String(config.quality ?? "85").trim();
    if (!inputFolder) throw new Error("Input folder is required.");
    if (!outputFolder) outputFolder = exportsDir();
    if (!fs.existsSync(IMAGE_CONVERTER_PY)) {
      throw new Error(`image_converter.py not found: ${IMAGE_CONVERTER_PY}`);
    }
    return spawnPythonJob({
      jobName: "converter",
      args: [
        IMAGE_CONVERTER_PY,
        "--input",
        inputFolder,
        "--output",
        outputFolder,
        "--format",
        format,
        "--quality",
        quality,
      ],
      logChannel: "converter-log-line",
      doneChannel: "converter-done",
      meta: { outputPath: outputFolder },
    });
  });

  ipcMain.handle("run-auditor", async (_event, config = {}) => {
    const url = String(config.url || "").trim();
    const mode = String(config.mode || "cro").trim() || "cro";
    if (!url) throw new Error("Store URL is required.");
    if (!fs.existsSync(MAIN_PY)) throw new Error(`main.py not found: ${MAIN_PY}`);
    return spawnPythonJob({
      jobName: "auditor",
      args: [MAIN_PY, "audit", "--url", url, "--mode", mode],
      logChannel: "auditor-log-line",
      doneChannel: "auditor-done",
      meta: {},
    });
  });

  ipcMain.handle("run-upload", async (_event, config = {}) => {
    const inputPath = String(config.inputPath || "").trim();
    if (!inputPath) throw new Error("Input file is required.");
    if (!fs.existsSync(inputPath)) throw new Error(`File not found: ${inputPath}`);
    if (!fs.existsSync(MAIN_PY)) throw new Error(`main.py not found: ${MAIN_PY}`);

    const mapping = config.mapping;
    const mappingJson =
      typeof mapping === "string"
        ? mapping
        : mapping
          ? JSON.stringify(mapping)
          : "";
    const outputPath = String(config.outputPath || "").trim();

    const args = [MAIN_PY, "upload", "--input", inputPath];
    if (mappingJson) {
      args.push("--mapping", mappingJson);
    }
    if (outputPath) {
      args.push("--output", outputPath);
    }

    return spawnPythonJob({
      jobName: "upload",
      args,
      logChannel: "upload-log-line",
      doneChannel: "upload-done",
      meta: { inputPath },
    });
  });

  ipcMain.handle("csv-merger:analyse", async (_event, payload = {}) => {
    if (!fs.existsSync(CSV_MERGER_CLI)) {
      throw new Error(`csv_merger_cli.py not found: ${CSV_MERGER_CLI}`);
    }
    const sources = Array.isArray(payload.sources) ? payload.sources : [];
    if (sources.length < 2) {
      throw new Error("Add at least 2 source files before analysing.");
    }
    return runPythonJson(CSV_MERGER_CLI, {
      action: "analyse",
      sources,
      settings: payload.settings || {},
    });
  });

  ipcMain.handle("csv-merger:merge", async (_event, payload = {}) => {
    if (!fs.existsSync(CSV_MERGER_CLI)) {
      throw new Error(`csv_merger_cli.py not found: ${CSV_MERGER_CLI}`);
    }
    const sources = Array.isArray(payload.sources) ? payload.sources : [];
    if (sources.length < 2) {
      throw new Error("Add at least 2 source files before merging.");
    }
    const settings = { ...(payload.settings || {}) };
    let outputFolder = String(settings.output_folder || "").trim();
    if (!outputFolder) {
      outputFolder = exportsDir();
      settings.output_folder = outputFolder;
    }

    return spawnPythonJobWithStdin({
      jobName: "merger",
      args: [CSV_MERGER_CLI],
      stdinPayload: {
        action: "merge",
        sources,
        settings,
        column_mappings: payload.column_mappings || {},
      },
      logChannel: "merger-log-line",
      doneChannel: "merger-done",
      meta: { outputPath: outputFolder },
    });
  });

  ipcMain.handle("csv-merger:open-folder", async (_event, folderPath) => {
    const p = String(folderPath || "").trim();
    if (!p || !fs.existsSync(p)) {
      return { ok: false, error: "Folder not found" };
    }
    const err = await shell.openPath(p);
    return { ok: !err, error: err || "" };
  });

  function ensureDataFile(filePath, fallback) {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    if (!fs.existsSync(filePath)) {
      fs.writeFileSync(filePath, JSON.stringify(fallback, null, 2), "utf8");
    }
  }

  function readJsonArray(filePath) {
    ensureDataFile(filePath, []);
    try {
      const raw = fs.readFileSync(filePath, "utf8");
      const data = JSON.parse(raw || "[]");
      return Array.isArray(data) ? data : [];
    } catch (_err) {
      return [];
    }
  }

  function writeJsonArray(filePath, data) {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    const arr = Array.isArray(data) ? data : [];
    fs.writeFileSync(filePath, JSON.stringify(arr, null, 2), "utf8");
    return { ok: true, path: filePath, count: arr.length };
  }

  ipcMain.handle("invoices:read-clients", async () => readJsonArray(CLIENTS_JSON()));
  ipcMain.handle("invoices:write-clients", async (_event, clients) =>
    writeJsonArray(CLIENTS_JSON(), clients)
  );
  ipcMain.handle("invoices:read-invoices", async () => readJsonArray(INVOICES_JSON()));
  ipcMain.handle("invoices:write-invoices", async (_event, invoices) =>
    writeJsonArray(INVOICES_JSON(), invoices)
  );

  function readInvoiceSettings() {
    ensureDataFile(INVOICE_SETTINGS_JSON(), DEFAULT_INVOICE_SETTINGS);
    try {
      const raw = fs.readFileSync(INVOICE_SETTINGS_JSON(), "utf8");
      const data = JSON.parse(raw || "{}");
      return { ...DEFAULT_INVOICE_SETTINGS, ...(data && typeof data === "object" ? data : {}) };
    } catch (_err) {
      return { ...DEFAULT_INVOICE_SETTINGS };
    }
  }

  function writeInvoiceSettings(settings) {
    fs.mkdirSync(path.dirname(INVOICE_SETTINGS_JSON()), { recursive: true });
    const next = {
      ...DEFAULT_INVOICE_SETTINGS,
      ...(settings && typeof settings === "object" ? settings : {}),
    };
    fs.writeFileSync(
      INVOICE_SETTINGS_JSON(),
      JSON.stringify(next, null, 2),
      "utf8"
    );
    return { ok: true, path: INVOICE_SETTINGS_JSON(), settings: next };
  }

  ipcMain.handle("invoices:read-settings", async () => readInvoiceSettings());
  ipcMain.handle("invoices:write-settings", async (_event, settings) =>
    writeInvoiceSettings(settings)
  );

  ipcMain.handle("invoices:export-pdf", async (_event, invoice = {}) => {
    if (!fs.existsSync(INVOICE_PDF_CLI)) {
      throw new Error(`invoice_pdf_cli.py not found: ${INVOICE_PDF_CLI}`);
    }
    const number = String(invoice.number || "INV-000").trim() || "INV-000";
    const safeName = number.replace(/[<>:"/\\|?*]/g, "_");
    const EXPORTS_DIR = exportsDir();
    const outputPath = path.join(EXPORTS_DIR, `${safeName}.pdf`);
    const result = await runPythonJson(INVOICE_PDF_CLI, {
      output_path: outputPath,
      invoice,
    });
    if (!result || result.ok === false) {
      const err =
        (result && result.errors && result.errors[0]) || "PDF export failed.";
      throw new Error(err);
    }
    const pdfPath = String(result.path || outputPath);
    if (fs.existsSync(pdfPath)) {
      await shell.openPath(pdfPath);
    }
    return { ok: true, path: pdfPath };
  });

  ipcMain.handle("expenses:read", async () => readJsonArray(EXPENSES_JSON()));
  ipcMain.handle("expenses:write", async (_event, expenses) =>
    writeJsonArray(EXPENSES_JSON(), expenses)
  );

  ipcMain.handle("expenses:export-csv", async (_event, payload = {}) => {
    const rows = Array.isArray(payload.expenses) ? payload.expenses : [];
    const month = String(payload.month || "expenses").trim() || "expenses";
    if (!rows.length) throw new Error("No expenses to export.");
    const EXPORTS_DIR = exportsDir();
    const safe = month.replace(/[<>:"/\\|?*\s]+/g, "-").toLowerCase();
    const outPath = path.join(EXPORTS_DIR, `expenses-${safe}.csv`);
    const escape = (v) => {
      const s = String(v == null ? "" : v);
      if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
      return s;
    };
    const lines = ["date,description,category,amount,currency,notes"];
    for (const row of rows) {
      lines.push(
        [
          escape(row.date),
          escape(row.description),
          escape(row.category),
          escape(row.amount),
          escape(row.currency),
          escape(row.notes),
        ].join(",")
      );
    }
    fs.writeFileSync(outPath, lines.join("\n") + "\n", "utf8");
    await shell.openPath(outPath);
    return { ok: true, path: outPath };
  });

  ipcMain.handle("expenses:export-pdf", async (_event, payload = {}) => {
    if (!fs.existsSync(EXPENSE_PDF_CLI)) {
      throw new Error(`expense_pdf_cli.py not found: ${EXPENSE_PDF_CLI}`);
    }
    const expenses = Array.isArray(payload.expenses) ? payload.expenses : [];
    const month = String(payload.month || "Expenses").trim() || "Expenses";
    if (!expenses.length) throw new Error("No expenses to export.");
    const safe = month.replace(/[<>:"/\\|?*\s]+/g, "-").toLowerCase();
    const EXPORTS_DIR = exportsDir();
    const outputPath = path.join(EXPORTS_DIR, `expenses-${safe}.pdf`);
    const result = await runPythonJson(EXPENSE_PDF_CLI, {
      output_path: outputPath,
      month,
      expenses,
    });
    if (!result || result.ok === false) {
      const err =
        (result && result.errors && result.errors[0]) || "PDF export failed.";
      throw new Error(err);
    }
    const pdfPath = String(result.path || outputPath);
    if (fs.existsSync(pdfPath)) {
      await shell.openPath(pdfPath);
    }
    return { ok: true, path: pdfPath };
  });

  // ── Lead Engine: Lead Finder
  ipcMain.handle("run-lead-finder", async (_event, config = {}) => {
    const scriptPath = path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "finder_cli.py"
    );
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`finder_cli.py not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs["lead-finder"];
    if (!job) throw new Error("Unknown job: lead-finder");
    if (job.proc) throw new Error("A lead-finder job is already running.");

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    job.stopped = false;
    job.meta = {};

    sendToRenderer(
      "lead-finder-log",
      `[INFO] CMD: ${PYTHON_EXE} ${scriptPath}`
    );

    const proc = spawn(PYTHON_EXE, [scriptPath], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const emitLines = (stream) => {
      const rl = readline.createInterface({
        input: stream,
        crlfDelay: Infinity,
      });
      rl.on("line", (line) => {
        const text = String(line);
        if (text.startsWith("<<<CAPTCHA>>>")) {
          sendToRenderer("lead-finder-captcha", true);
          return;
        }
        if (text.startsWith("<<<CAPTCHA_DONE>>>")) {
          sendToRenderer("lead-finder-captcha-done", true);
          return;
        }
        if (text.startsWith("<<<RESULT>>>")) {
          try {
            const result = JSON.parse(text.slice("<<<RESULT>>>".length));
            job.meta.result = result;
            sendToRenderer("lead-finder-result", result);
          } catch (_err) {
            /* ignore parse errors */
          }
          return;
        }
        sendToRenderer("lead-finder-log", text);
      });
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      sendToRenderer(
        "lead-finder-log",
        `[ERROR] Failed to start Python: ${err.message}`
      );
      job.proc = null;
      sendToRenderer("lead-finder-done", {
        code: -1,
        stopped: false,
        error: err.message,
        ...job.meta,
      });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      sendToRenderer("lead-finder-done", {
        code: code == null ? -1 : code,
        stopped: wasStopped,
        ...job.meta,
      });
    });

    try {
      proc.stdin.write(JSON.stringify(config || {}));
      proc.stdin.end();
    } catch (err) {
      sendToRenderer(
        "lead-finder-log",
        `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
      );
    }

    return { ok: true, pid: proc.pid };
  });

  ipcMain.on("stop-lead-finder", () => {
    killJob("lead-finder");
  });

  // ── Lead Engine: Store Auditor
  ipcMain.handle("run-store-auditor", async (_event, config = {}) => {
    const scriptPath = path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "auditor_cli.py"
    );
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`auditor_cli.py not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs["store-auditor"];
    if (!job) throw new Error("Unknown job: store-auditor");
    if (job.proc) throw new Error("A store-auditor job is already running.");

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    job.stopped = false;
    job.meta = {};

    sendToRenderer(
      "store-auditor-log",
      `[INFO] CMD: ${PYTHON_EXE} ${scriptPath}`
    );

    const proc = spawn(PYTHON_EXE, [scriptPath], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const emitLines = (stream) => {
      const rl = readline.createInterface({
        input: stream,
        crlfDelay: Infinity,
      });
      rl.on("line", (line) => {
        const text = String(line);
        if (text.startsWith("<<<AUDIT_RESULT>>>")) {
          try {
            const result = JSON.parse(
              text.slice("<<<AUDIT_RESULT>>>".length)
            );
            job.meta.result = result;
            sendToRenderer("store-auditor-result", result);
          } catch (_err) {
            /* ignore parse errors */
          }
          return;
        }
        sendToRenderer("store-auditor-log", text);
      });
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      sendToRenderer(
        "store-auditor-log",
        `[ERROR] Failed to start Python: ${err.message}`
      );
      job.proc = null;
      sendToRenderer("store-auditor-done", {
        code: -1,
        stopped: false,
        error: err.message,
        ...job.meta,
      });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      sendToRenderer("store-auditor-done", {
        code: code == null ? -1 : code,
        stopped: wasStopped,
        ...job.meta,
      });
    });

    try {
      proc.stdin.write(JSON.stringify(config || {}));
      proc.stdin.end();
    } catch (err) {
      sendToRenderer(
        "store-auditor-log",
        `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
      );
    }

    return { ok: true, pid: proc.pid };
  });

  ipcMain.on("stop-store-auditor", () => {
    killJob("store-auditor");
  });

  // ── Lead Engine: Store Auditor (batch over leads)
  ipcMain.handle("run-lead-auditor", async (_event, config = {}) => {
    const scriptPath = path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "auditor_cli.py"
    );
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`auditor_cli.py not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs["lead-auditor"];
    if (!job) throw new Error("Unknown job: lead-auditor");
    if (job.proc || job.looping) {
      throw new Error("A lead-auditor job is already running.");
    }

    const leads = Array.isArray(config.leads) ? config.leads : [];
    // outputFolder optional — auditor_cli resolves master leads/{domain}_{date}/
    const outputFolder = String(config.outputFolder || "").trim();
    const mode = String(config.mode || "batch").trim() || "batch";
    if (!leads.length) {
      throw new Error("No leads to audit.");
    }

    job.stopped = false;
    job.looping = true;
    job.meta = {};

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    const runOne = (lead) =>
      new Promise((resolve) => {
        if (job.stopped) {
          resolve();
          return;
        }
        const url = String((lead && (lead.website || lead.url)) || "").trim();
        if (!url) {
          sendToRenderer(
            "lead-auditor-log",
            `[WARNING] Skipping lead with no website: ${JSON.stringify(lead && lead.name ? lead.name : lead)}`
          );
          resolve();
          return;
        }

        const payload = { url, mode, outputFolder };
        sendToRenderer(
          "lead-auditor-log",
          `[INFO] Auditing: ${url}`
        );

        const proc = spawn(PYTHON_EXE, [scriptPath], {
          cwd: PROJECT_ROOT,
          env,
          windowsHide: true,
        });
        job.proc = proc;

        const emitLines = (stream) => {
          const rl = readline.createInterface({
            input: stream,
            crlfDelay: Infinity,
          });
          rl.on("line", (line) => {
            const text = String(line);
            if (text.startsWith("<<<AUDIT_RESULT>>>")) {
              try {
                const result = JSON.parse(
                  text.slice("<<<AUDIT_RESULT>>>".length)
                );
                sendToRenderer("lead-auditor-result", result);
              } catch (_err) {
                /* ignore parse errors */
              }
              return;
            }
            sendToRenderer("lead-auditor-log", text);
          });
        };
        if (proc.stdout) emitLines(proc.stdout);
        if (proc.stderr) emitLines(proc.stderr);

        proc.on("error", (err) => {
          sendToRenderer(
            "lead-auditor-log",
            `[ERROR] Failed to start Python: ${err.message}`
          );
          job.proc = null;
          resolve();
        });

        proc.on("close", () => {
          job.proc = null;
          resolve();
        });

        try {
          proc.stdin.write(JSON.stringify(payload));
          proc.stdin.end();
        } catch (err) {
          sendToRenderer(
            "lead-auditor-log",
            `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
          );
          try {
            proc.kill();
          } catch (_e) {
            /* ignore */
          }
          job.proc = null;
          resolve();
        }
      });

    (async () => {
      const total = leads.length;
      let done = 0;
      sendToRenderer("lead-auditor-progress", { done: 0, total });
      for (const lead of leads) {
        if (job.stopped) break;
        await runOne(lead);
        done += 1;
        sendToRenderer("lead-auditor-progress", { done, total });
      }
      const wasStopped = job.stopped;
      job.looping = false;
      job.stopped = false;
      job.proc = null;
      sendToRenderer("lead-auditor-done", {
        stopped: wasStopped,
        done,
        total,
      });
    })();

    return { ok: true };
  });

  ipcMain.on("stop-lead-auditor", () => {
    const job = jobs["lead-auditor"];
    if (job) job.stopped = true;
    killJob("lead-auditor");
  });

  // ── Lead Engine: Proposal Generator (batch over lead+audit pairs)
  ipcMain.handle("run-proposal-generator", async (_event, config = {}) => {
    const scriptPath = path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "proposal_cli.py"
    );
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`proposal_cli.py not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs["proposal-generator"];
    if (!job) throw new Error("Unknown job: proposal-generator");
    if (job.proc || job.looping) {
      throw new Error("A proposal-generator job is already running.");
    }

    const leads = Array.isArray(config.leads) ? config.leads : [];
    const auditResults = Array.isArray(config.auditResults)
      ? config.auditResults
      : [];
    const location = String(config.location || "").trim();
    // outputFolder optional — proposal_cli resolves master leads/{domain}_{date}/
    const outputFolder = String(config.outputFolder || "").trim();
    if (!auditResults.length && !leads.length) {
      throw new Error("No audit results to generate proposals from.");
    }

    const normHost = (raw) => {
      const s = String(raw || "")
        .trim()
        .toLowerCase()
        .replace(/^https?:\/\//, "")
        .replace(/^www\./, "");
      return s.split("/")[0];
    };

    const pairs = [];
    const usedAudits = new Set();
    for (const lead of leads) {
      const host = normHost(lead && (lead.website || lead.url));
      let audit = null;
      let auditIdx = -1;
      for (let i = 0; i < auditResults.length; i++) {
        if (usedAudits.has(i)) continue;
        const a = auditResults[i] || {};
        const aHost = normHost(a.domain || a.url);
        if (host && aHost && (host === aHost || host.includes(aHost) || aHost.includes(host))) {
          audit = a;
          auditIdx = i;
          break;
        }
      }
      if (!audit && auditResults.length === 1 && leads.length === 1) {
        audit = auditResults[0];
        auditIdx = 0;
      }
      if (audit) {
        if (auditIdx >= 0) usedAudits.add(auditIdx);
        pairs.push({ lead: lead || {}, audit });
      }
    }
    // Any unmatched audits still get a proposal with synthetic lead
    for (let i = 0; i < auditResults.length; i++) {
      if (usedAudits.has(i)) continue;
      const a = auditResults[i] || {};
      pairs.push({
        lead: {
          name: a.domain || a.url || "Store",
          website: a.url || a.domain || "",
        },
        audit: a,
      });
    }

    if (!pairs.length) {
      throw new Error("Could not pair leads with audit results.");
    }

    job.stopped = false;
    job.looping = true;
    job.meta = {};

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    const runOne = (pair) =>
      new Promise((resolve) => {
        if (job.stopped) {
          resolve();
          return;
        }
        const payload = {
          lead: pair.lead || {},
          audit: pair.audit || {},
          location,
          outputFolder,
        };
        const label =
          (pair.lead && pair.lead.name) ||
          (pair.audit && pair.audit.domain) ||
          "store";
        sendToRenderer("proposal-log", `[INFO] Generating proposal: ${label}`);

        const proc = spawn(PYTHON_EXE, [scriptPath], {
          cwd: PROJECT_ROOT,
          env,
          windowsHide: true,
        });
        job.proc = proc;

        const emitLines = (stream) => {
          const rl = readline.createInterface({
            input: stream,
            crlfDelay: Infinity,
          });
          rl.on("line", (line) => {
            const text = String(line);
            if (text.startsWith("<<<PROPOSAL_RESULT>>>")) {
              try {
                const result = JSON.parse(
                  text.slice("<<<PROPOSAL_RESULT>>>".length)
                );
                sendToRenderer("proposal-result", result);
              } catch (_err) {
                /* ignore */
              }
              return;
            }
            sendToRenderer("proposal-log", text);
          });
        };
        if (proc.stdout) emitLines(proc.stdout);
        if (proc.stderr) emitLines(proc.stderr);

        proc.on("error", (err) => {
          sendToRenderer(
            "proposal-log",
            `[ERROR] Failed to start Python: ${err.message}`
          );
          job.proc = null;
          resolve();
        });

        proc.on("close", () => {
          job.proc = null;
          resolve();
        });

        try {
          proc.stdin.write(JSON.stringify(payload));
          proc.stdin.end();
        } catch (err) {
          sendToRenderer(
            "proposal-log",
            `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
          );
          try {
            proc.kill();
          } catch (_e) {
            /* ignore */
          }
          job.proc = null;
          resolve();
        }
      });

    (async () => {
      const total = pairs.length;
      let done = 0;
      sendToRenderer("proposal-progress", { done: 0, total });
      for (const pair of pairs) {
        if (job.stopped) break;
        await runOne(pair);
        done += 1;
        sendToRenderer("proposal-progress", { done, total });
      }
      const wasStopped = job.stopped;
      job.looping = false;
      job.stopped = false;
      job.proc = null;
      sendToRenderer("proposal-done", {
        stopped: wasStopped,
        done,
        total,
      });
    })();

    return { ok: true };
  });

  ipcMain.on("stop-proposal-generator", () => {
    const job = jobs["proposal-generator"];
    if (job) job.stopped = true;
    killJob("proposal-generator");
  });

  // ── Lead Engine: Outreach Engine
  function outreachScriptPath() {
    return path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "outreach_cli.py"
    );
  }

  function spawnOutreachArgs(args) {
    return new Promise((resolve, reject) => {
      const scriptPath = outreachScriptPath();
      if (!fs.existsSync(scriptPath)) {
        reject(new Error(`outreach_cli.py not found: ${scriptPath}`));
        return;
      }
      ensurePython();
      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";

      sendToRenderer(
        "outreach-log",
        `[INFO] CMD: ${PYTHON_EXE} ${scriptPath} ${args.join(" ")}`
      );

      const proc = spawn(PYTHON_EXE, [scriptPath, ...args], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });

      let resultPayload = null;
      const gate = settleWithTimeout(
        proc,
        PYTHON_IPC_TIMEOUT_MS,
        "Outreach",
        (err, value) => {
          if (err) {
            sendToRenderer("outreach-log", `[ERROR] ${err.message}`);
            reject(err);
          } else resolve(value);
        }
      );

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (text.startsWith("<<<OUTREACH_RESULT>>>")) {
            try {
              resultPayload = JSON.parse(
                text.slice("<<<OUTREACH_RESULT>>>".length)
              );
              sendToRenderer("outreach-result", resultPayload);
            } catch (_err) {
              /* ignore */
            }
            return;
          }
          sendToRenderer("outreach-log", text);
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        sendToRenderer(
          "outreach-log",
          `[ERROR] Failed to start Python: ${err.message}`
        );
        gate.finish(err);
      });

      proc.on("close", (code) => {
        if (code && code !== 0 && !resultPayload) {
          gate.finish(new Error(`Outreach process exited with code ${code}`));
          return;
        }
        gate.finish(null, resultPayload || { ok: true, code });
      });
    });
  }

  ipcMain.handle("outreach:add", async (_event, config = {}) => {
    const brand = String(config.brandName || config.brand || "").trim();
    const email = String(config.email || config.recipientEmail || "").trim();
    const proposal = String(config.proposalPdfPath || config.proposal || "").trim();
    const region = String(config.region || "").trim();
    const campaignId = config.campaignId || config.campaign_id || "";
    const issues = Array.isArray(config.issues)
      ? config.issues.join(",")
      : String(config.issues || "").trim();
    if (!brand || !email) {
      throw new Error("Brand name and recipient email are required.");
    }
    const args = [
      "add",
      "--brand",
      brand,
      "--email",
      email,
      "--proposal",
      proposal,
      "--issues",
      issues,
      "--region",
      region,
    ];
    if (campaignId) {
      args.push("--campaign-id", String(campaignId));
    }
    return spawnOutreachArgs(args);
  });

  ipcMain.handle("outreach:status", async () => spawnOutreachArgs(["status"]));

  // Alias used by Outreach queue table — same payload as status (includes email_N_sent)
  ipcMain.handle("outreach:getAll", async () => spawnOutreachArgs(["status"]));

  ipcMain.handle("outreach:process", async () => spawnOutreachArgs(["process"]));

  /**
   * Restore Lead Engine step unlocks after restart by inspecting
   * output-folder artifacts + SQLite DBs (outreach_queue / crm).
   */
  ipcMain.handle("lead-engine:check-unlocks", async (_event, _payload = {}) => {
    const unlocks = {
      auditor: false,
      proposal: false,
      outreach: false,
      crm: false,
      retention: true,
      inbound: true,
      auditCount: 0,
      proposalCount: 0,
      outreachCount: 0,
      crmCount: 0,
    };

    const scanDir = (dir, depth = 0) => {
      if (!dir || depth > 4) return;
      let entries = [];
      try {
        if (!fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) return;
        entries = fs.readdirSync(dir);
      } catch (_err) {
        return;
      }
      for (const name of entries) {
        const full = path.join(dir, name);
        let st;
        try {
          st = fs.statSync(full);
        } catch (_err) {
          continue;
        }
        if (st.isDirectory()) {
          scanDir(full, depth + 1);
          continue;
        }
        const lower = name.toLowerCase();
        if (
          (lower.startsWith("audit_") && lower.endsWith(".pdf")) ||
          (lower.includes("audit") && lower.endsWith(".csv")) ||
          lower === "leads.csv" ||
          (lower.startsWith("leads_") && lower.endsWith(".csv")) ||
          (lower.startsWith("run_") && false)
        ) {
          unlocks.auditor = true;
          if (lower.startsWith("audit_") || lower.includes("audit")) {
            unlocks.auditCount += 1;
          }
          if (lower === "leads.csv" || lower.startsWith("leads_")) {
            unlocks.auditor = true;
          }
        }
        if (lower.startsWith("proposal_") && lower.endsWith(".pdf")) {
          unlocks.proposal = true;
          unlocks.proposalCount += 1;
        }
      }
    };

    scanDir(masterPath("leads"));
    scanDir(exportsDir());

    const countSqlite = (dbFile, sql) => {
      try {
        const dbPath = path.join(dbDir(), dbFile);
        if (!fs.existsSync(dbPath)) return 0;
        const { execFileSync } = require("child_process");
        const script = `
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    n = conn.execute(sys.argv[2]).fetchone()[0]
except Exception:
    n = 0
print(int(n or 0))
conn.close()
`.trim();
        const out = execFileSync(
          PYTHON_EXE,
          ["-c", script, dbPath, sql],
          { encoding: "utf8", timeout: 8000, windowsHide: true }
        );
        return parseInt(String(out || "0").trim(), 10) || 0;
      } catch (_err) {
        return 0;
      }
    };

    unlocks.outreachCount = countSqlite(
      "outreach_queue.db",
      "SELECT COUNT(*) FROM outreach_queue"
    );
    unlocks.crmCount = countSqlite("crm.db", "SELECT COUNT(*) FROM leads");
    if (unlocks.outreachCount > 0) unlocks.outreach = true;
    if (unlocks.crmCount > 0) unlocks.crm = true;

    if (unlocks.crm || unlocks.outreach) {
      unlocks.proposal = true;
      unlocks.auditor = true;
    }
    if (unlocks.proposal) unlocks.auditor = true;

    return { ok: true, unlocks, masterFolder: getMasterFolder() };
  });

  ipcMain.handle("config:getMasterFolder", async () => {
    const master = getMasterFolder();
    return {
      ok: true,
      masterFolder: master,
      path: master,
      version: readAppConfig().version || "1.4.0",
    };
  });

  ipcMain.handle("config:setMasterFolder", async (_event, payload = {}) => {
    const next = String(
      (payload && (payload.path || payload.masterFolder || payload.folder)) || ""
    ).trim();
    if (!next) throw new Error("Master folder path is required.");
    // Refuse C: drive for data storage
    if (/^[cC]:/.test(next)) {
      throw new Error("Data folder cannot be on the C: drive. Choose a path on D: or another drive.");
    }
    writeAppConfig({
      ...readAppConfig(),
      master_folder: next,
    });
    ensureMasterStructure(next);
    return { ok: true, masterFolder: next, path: next };
  });

  ipcMain.handle("config:bootstrap", async () => {
    return { ok: true, ...bootstrapMasterDataFolder() };
  });

  ipcMain.handle("outreach:pause", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Lead id is required.");
    return spawnOutreachArgs(["pause", "--id", String(id)]);
  });

  ipcMain.handle("outreach:resume", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Lead id is required.");
    return spawnOutreachArgs(["resume", "--id", String(id)]);
  });

  ipcMain.handle("outreach:start-scheduler", async () => {
    // Deprecated per-module scheduler — use master scheduler
    const result = startMasterScheduler();
    sendToRenderer("outreach-scheduler-started", result);
    return result;
  });

  ipcMain.on("outreach:stop-scheduler", () => {
    killJob("scheduler");
    sendToRenderer("outreach-scheduler-done", { stopped: true });
  });

  // ── Lead Engine: CRM
  function crmScriptPath() {
    return path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "crm_cli.py"
    );
  }

  function spawnCrmArgs(args) {
    return new Promise((resolve, reject) => {
      const scriptPath = crmScriptPath();
      if (!fs.existsSync(scriptPath)) {
        reject(new Error(`crm_cli.py not found: ${scriptPath}`));
        return;
      }
      ensurePython();
      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";

      sendToRenderer(
        "crm-log",
        `[INFO] CMD: ${PYTHON_EXE} ${scriptPath} ${args.join(" ")}`
      );

      const proc = spawn(PYTHON_EXE, [scriptPath, ...args], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });

      let resultPayload = null;
      const gate = settleWithTimeout(
        proc,
        PYTHON_IPC_TIMEOUT_MS,
        "CRM",
        (err, value) => {
          if (err) {
            sendToRenderer("crm-log", `[ERROR] ${err.message}`);
            reject(err);
          } else resolve(value);
        }
      );

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (text.startsWith("<<<CRM_RESULT>>>")) {
            try {
              resultPayload = JSON.parse(text.slice("<<<CRM_RESULT>>>".length));
              sendToRenderer("crm-result", resultPayload);
            } catch (_err) {
              /* ignore */
            }
            return;
          }
          sendToRenderer("crm-log", text);
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        sendToRenderer("crm-log", `[ERROR] Failed to start Python: ${err.message}`);
        gate.finish(err);
      });

      proc.on("close", (code) => {
        if (code && code !== 0 && !resultPayload) {
          gate.finish(new Error(`CRM process exited with code ${code}`));
          return;
        }
        gate.finish(null, resultPayload || { ok: true, code });
      });
    });
  }

  ipcMain.handle("crm:sync", async () => spawnCrmArgs(["sync"]));

  ipcMain.handle("crm:getLeads", async (_event, filters = {}) => {
    const args = ["list"];
    if (filters.status) args.push("--status", String(filters.status));
    if (filters.region) args.push("--region", String(filters.region));
    if (filters.search) args.push("--search", String(filters.search));
    if (
      filters.campaignId != null &&
      String(filters.campaignId).trim() !== ""
    ) {
      args.push("--campaign-id", String(filters.campaignId));
    } else if (
      filters.campaign_id != null &&
      String(filters.campaign_id).trim() !== ""
    ) {
      args.push("--campaign-id", String(filters.campaign_id));
    }
    return spawnCrmArgs(args);
  });

  ipcMain.handle("crm:getDetail", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Lead id is required.");
    return spawnCrmArgs(["detail", "--id", String(id)]);
  });

  ipcMain.handle("crm:updateStatus", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const status = String(payload.status || payload.set || "").trim();
    if (!id || !status) throw new Error("Lead id and status are required.");
    return spawnCrmArgs(["status", "--id", String(id), "--set", status]);
  });

  ipcMain.handle("crm:addNote", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const text = String(payload.text || payload.content || "").trim();
    if (!id || !text) throw new Error("Lead id and note text are required.");
    return spawnCrmArgs(["note", "--id", String(id), "--text", text]);
  });

  ipcMain.handle("crm:addReply", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const text = String(payload.text || payload.description || "Reply received").trim();
    if (!id) throw new Error("Lead id is required.");
    return spawnCrmArgs(["reply", "--id", String(id), "--text", text]);
  });

  ipcMain.handle("crm:setReminder", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const text = String(payload.text || payload.reminder_text || "").trim();
    const due = String(payload.due || payload.due_date || "").trim();
    if (!id || !text || !due) {
      throw new Error("Lead id, reminder text, and due date are required.");
    }
    return spawnCrmArgs([
      "reminder",
      "--id",
      String(id),
      "--text",
      text,
      "--due",
      due,
    ]);
  });

  ipcMain.handle("crm:getReminders", async () =>
    spawnCrmArgs(["reminders"])
  );

  ipcMain.handle("crm:markReminderDone", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Reminder id is required.");
    return spawnCrmArgs(["reminder-done", "--id", String(id)]);
  });

  ipcMain.handle("crm:getStats", async () => spawnCrmArgs(["stats"]));

  ipcMain.handle("crm:getAuditScore", async (_event, payload = {}) => {
    const id = Number(payload.id || 0);
    const domain = String(payload.domain || "").trim();
    if (!id && !domain) {
      return { ok: true, has_audit: false, score: null };
    }
    const args = ["audit-score"];
    if (id) args.push("--id", String(id));
    if (domain) args.push("--domain", domain);
    return spawnCrmArgs(args);
  });

  ipcMain.handle("crm:start-scheduler", async () => startMasterScheduler());

  ipcMain.on("crm:stop-scheduler", () => {
    killJob("scheduler");
  });

  // ── Lead Engine: Campaigns
  function campaignScriptPath() {
    return path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "campaign_cli.py"
    );
  }

  function spawnCampaignArgs(args) {
    return new Promise((resolve, reject) => {
      const scriptPath = campaignScriptPath();
      if (!fs.existsSync(scriptPath)) {
        reject(new Error(`campaign_cli.py not found: ${scriptPath}`));
        return;
      }
      ensurePython();
      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";

      sendToRenderer(
        "campaign-log",
        `[INFO] CMD: ${PYTHON_EXE} ${scriptPath} ${args.join(" ")}`
      );

      const proc = spawn(PYTHON_EXE, [scriptPath, ...args], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });

      let resultPayload = null;
      const gate = settleWithTimeout(
        proc,
        PYTHON_IPC_TIMEOUT_MS,
        "Campaign",
        (err, value) => {
          if (err) {
            sendToRenderer("campaign-log", `[ERROR] ${err.message}`);
            reject(err);
          } else resolve(value);
        }
      );

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (text.startsWith("<<<CAMPAIGN_RESULT>>>")) {
            try {
              resultPayload = JSON.parse(
                text.slice("<<<CAMPAIGN_RESULT>>>".length)
              );
              sendToRenderer("campaign-result", resultPayload);
            } catch (_err) {
              /* ignore */
            }
            return;
          }
          sendToRenderer("campaign-log", text);
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        sendToRenderer(
          "campaign-log",
          `[ERROR] Failed to start Python: ${err.message}`
        );
        gate.finish(err);
      });

      proc.on("close", (code) => {
        if (code && code !== 0 && !resultPayload) {
          gate.finish(
            new Error(`Campaign process exited with code ${code}`)
          );
          return;
        }
        gate.finish(null, resultPayload || { ok: true, code });
      });
    });
  }

  ipcMain.handle("campaign:create", async (_event, payload = {}) => {
    const name = String(payload.name || "").trim();
    const niche = String(payload.niche || "").trim();
    const location = String(payload.location || "").trim();
    if (!name) throw new Error("Campaign name is required.");
    return spawnCampaignArgs([
      "create",
      "--name",
      name,
      "--niche",
      niche,
      "--location",
      location,
    ]);
  });

  ipcMain.handle("campaign:list", async (_event, payload = {}) => {
    const args = ["list"];
    if (payload && (payload.activeOnly || payload.active_only)) {
      args.push("--active-only");
    }
    return spawnCampaignArgs(args);
  });

  ipcMain.handle("campaign:get", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Campaign id is required.");
    return spawnCampaignArgs(["get", "--id", String(id)]);
  });

  ipcMain.handle("campaign:archive", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Campaign id is required.");
    return spawnCampaignArgs(["archive", "--id", String(id)]);
  });

  /**
   * Campaign-scoped Lead Engine step progress.
   * Returns { step1, step2, step3, step4 } booleans for unlock UI.
   */
  async function getCampaignProgress(campaignId) {
    const id = Number(campaignId);
    if (!id) {
      return {
        ok: true,
        campaign_id: null,
        step1: false,
        step2: false,
        step3: false,
        step4: false,
      };
    }
    return spawnCampaignArgs(["progress", "--id", String(id)]);
  }

  ipcMain.handle("campaign:getProgress", async (_event, payload = {}) => {
    const id = Number(
      (payload && typeof payload === "object"
        ? payload.campaignId || payload.campaign_id || payload.id
        : payload) || 0
    );
    return getCampaignProgress(id);
  });

  // ── Lead Engine: Retention Monitor
  function retentionScriptPath() {
    return path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "retention_cli.py"
    );
  }

  function spawnRetentionArgs(args) {
    return new Promise((resolve, reject) => {
      const scriptPath = retentionScriptPath();
      if (!fs.existsSync(scriptPath)) {
        reject(new Error(`retention_cli.py not found: ${scriptPath}`));
        return;
      }
      ensurePython();
      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";

      sendToRenderer(
        "retention-log",
        `[INFO] CMD: ${PYTHON_EXE} ${scriptPath} ${args.join(" ")}`
      );

      const proc = spawn(PYTHON_EXE, [scriptPath, ...args], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });

      let resultPayload = null;
      const gate = settleWithTimeout(
        proc,
        PYTHON_IPC_TIMEOUT_MS,
        "Retention",
        (err, value) => {
          if (err) {
            sendToRenderer("retention-log", `[ERROR] ${err.message}`);
            reject(err);
          } else resolve(value);
        }
      );

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (text.startsWith("<<<RETENTION_RESULT>>>")) {
            try {
              resultPayload = JSON.parse(
                text.slice("<<<RETENTION_RESULT>>>".length)
              );
              sendToRenderer("retention-result", resultPayload);
            } catch (_err) {
              /* ignore */
            }
            return;
          }
          sendToRenderer("retention-log", text);
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        sendToRenderer(
          "retention-log",
          `[ERROR] Failed to start Python: ${err.message}`
        );
        gate.finish(err);
      });

      proc.on("close", (code) => {
        if (code && code !== 0 && !resultPayload) {
          gate.finish(new Error(`Retention process exited with code ${code}`));
          return;
        }
        gate.finish(null, resultPayload || { ok: true, code });
      });
    });
  }

  ipcMain.handle("retention:sync", async () => spawnRetentionArgs(["sync"]));

  ipcMain.handle("retention:getAll", async (_event, filters = {}) => {
    const args = ["list"];
    if (filters.status) args.push("--status", String(filters.status));
    return spawnRetentionArgs(args);
  });

  ipcMain.handle("retention:getDue", async () => spawnRetentionArgs(["due"]));

  ipcMain.handle("retention:logTouchpoint", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const type = String(payload.type || payload.touchpoint_type || "").trim();
    const notes = String(payload.notes || "").trim();
    if (!id || !type) throw new Error("Client id and touchpoint type are required.");
    return spawnRetentionArgs([
      "touchpoint",
      "--id",
      String(id),
      "--type",
      type,
      "--notes",
      notes,
    ]);
  });

  ipcMain.handle("retention:setFollowup", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const date = String(payload.date || "").trim();
    const notes = String(payload.notes || "").trim();
    if (!id || !date) throw new Error("Client id and date are required.");
    return spawnRetentionArgs([
      "followup",
      "--id",
      String(id),
      "--date",
      date,
      "--notes",
      notes,
    ]);
  });

  ipcMain.handle("retention:getUpsellSuggestion", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Client id is required.");
    return spawnRetentionArgs(["suggest", "--id", String(id)]);
  });

  ipcMain.handle("retention:getStats", async () =>
    spawnRetentionArgs(["stats"])
  );

  ipcMain.handle("retention:markChurned", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Client id is required.");
    return spawnRetentionArgs(["churn", "--id", String(id)]);
  });

  ipcMain.handle("retention:getDetail", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Client id is required.");
    return spawnRetentionArgs(["detail", "--id", String(id)]);
  });

  ipcMain.handle("retention:setWork", async (_event, payload = {}) => {
    const id = Number(payload.id);
    const text = String(payload.text || "").trim();
    if (!id || !text) throw new Error("Client id and work text are required.");
    return spawnRetentionArgs(["work", "--id", String(id), "--text", text]);
  });

  ipcMain.handle("retention:start-scheduler", async () => startMasterScheduler());

  // ── Lead Engine: Inbound Trap
  function inboundScriptPath() {
    return path.join(
      PROJECT_ROOT,
      "sentivo_extractor",
      "cli",
      "lead_engine",
      "inbound_cli.py"
    );
  }

  function spawnInboundArgs(args, options = {}) {
    const quiet =
      options.quiet === true ||
      args[0] === "list" ||
      args[0] === "stats" ||
      args[0] === "detail";

    const shouldForwardLogLine = (text) => {
      if (!text) return false;
      if (text.startsWith("[ERROR]")) return true;
      if (quiet) return false;
      // Keep meaningful pipeline events only
      const keep =
        /new lead|received|status\s*→|status change|audit complete|proposal complete|outreach queued|pipeline complete|failed|Simulat|Starting inbound|Webhook/i;
      if (text.startsWith("[INFO]") || text.startsWith("[WARNING]")) {
        return keep.test(text);
      }
      return true;
    };

    return new Promise((resolve, reject) => {
      const scriptPath = inboundScriptPath();
      if (!fs.existsSync(scriptPath)) {
        reject(new Error(`inbound_cli.py not found: ${scriptPath}`));
        return;
      }
      ensurePython();
      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";

      if (!quiet) {
        sendToRenderer(
          "inbound-log",
          `[INFO] CMD: ${PYTHON_EXE} ${scriptPath} ${args.join(" ")}`
        );
      }

      const proc = spawn(PYTHON_EXE, [scriptPath, ...args], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });

      let resultPayload = null;
      const gate = settleWithTimeout(
        proc,
        PYTHON_IPC_TIMEOUT_MS,
        "Inbound",
        (err, value) => {
          if (err) {
            sendToRenderer("inbound-log", `[ERROR] ${err.message}`);
            reject(err);
          } else resolve(value);
        }
      );

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (text.startsWith("<<<INBOUND_RESULT>>>")) {
            try {
              resultPayload = JSON.parse(
                text.slice("<<<INBOUND_RESULT>>>".length)
              );
              // Quiet routine fetches must not broadcast — avoids UI refresh loops
              if (!quiet) {
                sendToRenderer("inbound-result", resultPayload);
              }
            } catch (_err) {
              /* ignore */
            }
            return;
          }
          if (shouldForwardLogLine(text)) {
            sendToRenderer("inbound-log", text);
          }
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        sendToRenderer(
          "inbound-log",
          `[ERROR] Failed to start Python: ${err.message}`
        );
        gate.finish(err);
      });

      proc.on("close", (code) => {
        if (code && code !== 0 && !resultPayload) {
          gate.finish(new Error(`Inbound process exited with code ${code}`));
          return;
        }
        gate.finish(null, resultPayload || { ok: true, code });
      });
    });
  }

  async function checkInboundHealth() {
    try {
      const http = require("http");
      return await new Promise((resolve) => {
        const req = http.get(
          { hostname: "127.0.0.1", port: 5678, path: "/health", timeout: 2500 },
          (res) => {
            let body = "";
            res.on("data", (chunk) => {
              body += chunk;
            });
            res.on("end", () => {
              try {
                const json = JSON.parse(body || "{}");
                resolve({
                  ok: res.statusCode === 200 && json.status === "ok",
                  running: true,
                  ...json,
                });
              } catch (_err) {
                resolve({ ok: false, running: res.statusCode === 200 });
              }
            });
          }
        );
        req.on("error", () => resolve({ ok: false, running: false }));
        req.on("timeout", () => {
          req.destroy();
          resolve({ ok: false, running: false });
        });
      });
    } catch (_err) {
      return { ok: false, running: false };
    }
  }

  ipcMain.handle("inbound:start", async () => {
    const scriptPath = inboundScriptPath();
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`inbound_cli.py not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs.inbound;
    if (!job) throw new Error("Unknown job: inbound");

    const existing = await checkInboundHealth();
    if (existing.running) {
      sendToRenderer("inbound-health", { ...existing, alreadyRunning: true });
      return { ok: true, alreadyRunning: true };
    }
    if (job.proc) {
      throw new Error("Inbound webhook process is already starting.");
    }

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";
    job.stopped = false;

    sendToRenderer(
      "inbound-log",
      `[INFO] Starting inbound webhook on port 5678`
    );

    const proc = spawn(PYTHON_EXE, [scriptPath, "start"], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    // Only forward meaningful webhook lines (not Flask request spam)
    const emitLines = (stream) => {
      const rl = readline.createInterface({
        input: stream,
        crlfDelay: Infinity,
      });
      rl.on("line", (line) => {
        const text = String(line);
        if (
          text.includes("[ERROR]") ||
          text.includes("Inbound webhook starting") ||
          text.includes("Inbound lead #") ||
          text.includes("pipeline") ||
          text.includes("Port ") ||
          text.includes("unavailable")
        ) {
          sendToRenderer("inbound-log", text);
        }
      });
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      job.proc = null;
      sendToRenderer(
        "inbound-log",
        `[ERROR] Inbound webhook failed: ${err.message}`
      );
      sendToRenderer("inbound-health", { ok: false, running: false, error: err.message });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      sendToRenderer("inbound-log", `[INFO] Inbound webhook exited (code ${code})`);
      sendToRenderer("inbound-health", {
        ok: false,
        running: false,
        stopped: wasStopped,
        code,
      });
    });

    // One-shot health check after Flask boots (no interval)
    setTimeout(async () => {
      const health = await checkInboundHealth();
      sendToRenderer("inbound-health", health);
    }, 1500);

    return { ok: true, pid: proc.pid };
  });

  ipcMain.handle("inbound:stop", async () => {
    const job = jobs.inbound;
    if (job) job.stopped = true;
    killJob("inbound");
    sendToRenderer("inbound-health", { ok: false, running: false, stopped: true });
    return { ok: true };
  });

  ipcMain.handle("inbound:checkStatus", async () => {
    // Silent — no CMD logs, no broadcast spam; caller uses return value
    return checkInboundHealth();
  });

  ipcMain.handle("inbound:getAll", async (_event, filters = {}) => {
    const args = ["list"];
    if (filters.status) args.push("--status", String(filters.status));
    return spawnInboundArgs(args, { quiet: true });
  });

  ipcMain.handle("inbound:getStats", async () =>
    spawnInboundArgs(["stats"], { quiet: true })
  );

  ipcMain.handle("inbound:retry", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Lead id is required.");
    return spawnInboundArgs(["retry", "--id", String(id)]);
  });

  ipcMain.handle("inbound:getDetail", async (_event, payload = {}) => {
    const id = Number(payload.id || payload);
    if (!id) throw new Error("Lead id is required.");
    return spawnInboundArgs(["detail", "--id", String(id)], { quiet: true });
  });

  ipcMain.handle("inbound:test", async (_event, payload = {}) => {
    const url = String(payload.url || payload.store_url || "").trim();
    const email = String(payload.email || "").trim();
    const brand = String(payload.brand || payload.brand_name || "").trim();
    if (!url) throw new Error("Store URL is required.");
    const args = ["test", "--url", url, "--email", email, "--brand", brand];
    return spawnInboundArgs(args);
  });

  // ── Master scheduler + auto-start services
  function masterSchedulerPath() {
    return path.join(PROJECT_ROOT, "sentivo_extractor", "cli", "scheduler.py");
  }

  function startMasterScheduler() {
    ensurePython();
    const scriptPath = masterSchedulerPath();
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`scheduler.py not found: ${scriptPath}`);
    }
    const job = jobs.scheduler;
    if (job.proc) {
      return { ok: true, alreadyRunning: true, pid: job.proc.pid };
    }

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";
    job.stopped = false;

    console.log(`[INFO] Starting master scheduler: ${PYTHON_EXE} ${scriptPath} start`);
    const proc = spawn(PYTHON_EXE, [scriptPath, "start"], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const emitLines = (stream) => {
      const rl = readline.createInterface({
        input: stream,
        crlfDelay: Infinity,
      });
      rl.on("line", (line) => {
        const text = String(line);
        console.log(text);
        sendToRenderer("scheduler-log", text);
      });
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      job.proc = null;
      console.error("[ERROR] Master scheduler failed:", err.message);
      sendToRenderer("scheduler-log", `[ERROR] ${err.message}`);
    });
    proc.on("close", (code) => {
      job.proc = null;
      job.stopped = false;
      console.log(`[INFO] Master scheduler exited (code ${code})`);
      sendToRenderer("scheduler-log", `[INFO] Master scheduler exited (code ${code})`);
    });

    return { ok: true, pid: proc.pid };
  }

  async function startInboundWebhookOnLaunch() {
    try {
      const health = await checkInboundHealth();
      if (health.running) {
        return { ok: true, alreadyRunning: true };
      }
      const scriptPath = inboundScriptPath();
      if (!fs.existsSync(scriptPath)) return { ok: false, error: "missing inbound_cli" };
      ensurePython();
      const job = jobs.inbound;
      if (job.proc) return { ok: true, alreadyRunning: true };

      const env = { ...process.env };
      env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
      env.PYTHONUTF8 = "1";
      job.stopped = false;

      const proc = spawn(PYTHON_EXE, [scriptPath, "start"], {
        cwd: PROJECT_ROOT,
        env,
        windowsHide: true,
      });
      job.proc = proc;

      const emitLines = (stream) => {
        const rl = readline.createInterface({
          input: stream,
          crlfDelay: Infinity,
        });
        rl.on("line", (line) => {
          const text = String(line);
          if (
            text.includes("[ERROR]") ||
            text.includes("Inbound webhook starting") ||
            text.includes("Inbound lead #") ||
            text.includes("unavailable")
          ) {
            sendToRenderer("inbound-log", text);
          }
        });
      };
      if (proc.stdout) emitLines(proc.stdout);
      if (proc.stderr) emitLines(proc.stderr);

      proc.on("error", (err) => {
        job.proc = null;
        sendToRenderer("inbound-log", `[ERROR] ${err.message}`);
      });
      proc.on("close", (code) => {
        job.proc = null;
        sendToRenderer("inbound-health", {
          ok: false,
          running: false,
          code,
        });
      });

      return { ok: true, pid: proc.pid };
    } catch (err) {
      console.error("[WARNING] Inbound webhook auto-start failed:", err);
      return { ok: false, error: String(err && err.message ? err.message : err) };
    }
  }

  // Expose for whenReady (defined inside registerIpc — store on module)
  global.__sentivoStartLeadEngineServices = () => {
    try {
      startMasterScheduler();
    } catch (err) {
      console.error("[WARNING] Master scheduler auto-start failed:", err);
    }
    startInboundWebhookOnLaunch().catch(() => {});
  };

  // ── Documents (letterhead / experience letter / stamp)
  function spawnDocumentsJob(scriptRelParts, config) {
    const scriptPath = path.join(PROJECT_ROOT, ...scriptRelParts);
    if (!fs.existsSync(scriptPath)) {
      throw new Error(`Script not found: ${scriptPath}`);
    }
    ensurePython();
    const job = jobs.documents;
    if (!job) throw new Error("Unknown job: documents");
    if (job.proc) throw new Error("A documents job is already running.");

    const env = { ...process.env };
    env.PYTHONPATH = PROJECT_ROOT + path.delimiter + (env.PYTHONPATH || "");
    env.PYTHONUTF8 = "1";

    job.stopped = false;
    job.meta = {};

    sendToRenderer("documents-log", `[INFO] CMD: ${PYTHON_EXE} ${scriptPath}`);

    const proc = spawn(PYTHON_EXE, [scriptPath], {
      cwd: PROJECT_ROOT,
      env,
      windowsHide: true,
    });
    job.proc = proc;

    const emitLines = (stream) => {
      const rl = readline.createInterface({
        input: stream,
        crlfDelay: Infinity,
      });
      rl.on("line", (line) => {
        const text = String(line);
        if (text.startsWith("<<<RESULT>>>")) {
          try {
            const result = JSON.parse(text.slice("<<<RESULT>>>".length));
            job.meta.result = result;
            sendToRenderer("documents-result", result);
          } catch (_err) {
            /* ignore */
          }
          return;
        }
        sendToRenderer("documents-log", text);
      });
    };
    if (proc.stdout) emitLines(proc.stdout);
    if (proc.stderr) emitLines(proc.stderr);

    proc.on("error", (err) => {
      sendToRenderer("documents-log", `[ERROR] Failed to start Python: ${err.message}`);
      job.proc = null;
      sendToRenderer("documents-error", { message: err.message });
    });

    proc.on("close", (code) => {
      const wasStopped = job.stopped;
      job.proc = null;
      job.stopped = false;
      if (!wasStopped && code && code !== 0 && !job.meta.result) {
        sendToRenderer("documents-error", {
          message: `Documents process exited with code ${code}`,
        });
      }
    });

    try {
      proc.stdin.write(JSON.stringify(config || {}));
      proc.stdin.end();
    } catch (err) {
      sendToRenderer(
        "documents-log",
        `[ERROR] Failed to send payload: ${err && err.message ? err.message : err}`
      );
      sendToRenderer("documents-error", {
        message: err && err.message ? err.message : String(err),
      });
    }

    return { ok: true, pid: proc.pid };
  }

  ipcMain.handle("documents:letterhead", async (_event, config = {}) =>
    spawnDocumentsJob(
      ["sentivo_extractor", "cli", "documents", "letterhead_cli.py"],
      config
    )
  );

  ipcMain.handle("documents:experience-letter", async (_event, config = {}) =>
    spawnDocumentsJob(
      ["sentivo_extractor", "cli", "documents", "experience_letter_cli.py"],
      config
    )
  );

  ipcMain.handle("documents:stamp", async (_event, config = {}) =>
    spawnDocumentsJob(
      ["sentivo_extractor", "cli", "documents", "stamp_cli.py"],
      config
    )
  );

  ipcMain.on("documents:stop", () => {
    killJob("documents");
  });
}

app.whenReady().then(() => {
  Menu.setApplicationMenu(null);
  const boot = bootstrapMasterDataFolder();
  registerIpc();
  createWindow();

  // One-time notice after window is ready
  if (boot && boot.notice) {
    setTimeout(() => {
      sendToRenderer("master-folder-notice", {
        message: boot.notice,
        masterFolder: boot.master_folder,
      });
      try {
        dialog.showMessageBox({
          type: "info",
          title: "Sentivo Data Folder",
          message: boot.notice,
          detail: "All leads, audits, proposals, databases, and logs are stored here.",
          buttons: ["OK"],
        });
      } catch (_err) {}
    }, 1200);
  }

  // Single master scheduler + Flask inbound webhook (no per-module schedulers)
  if (typeof global.__sentivoStartLeadEngineServices === "function") {
    global.__sentivoStartLeadEngineServices();
  }

  autoUpdater.checkForUpdatesAndNotify();

  autoUpdater.on("update-available", (info) => {
    dialog.showMessageBox({
      type: "info",
      title: "Update Available",
      message: `Version ${info.version} is available. Downloading now...`,
      buttons: ["OK"],
    });
  });

  autoUpdater.on("update-downloaded", (info) => {
    dialog
      .showMessageBox({
        type: "info",
        title: "Update Ready",
        message: `Version ${info.version} downloaded. Restart to install.`,
        buttons: ["Restart Now", "Later"],
      })
      .then((result) => {
        if (result.response === 0) autoUpdater.quitAndInstall();
      });
  });

  autoUpdater.on("error", (err) => {
    console.log("Auto-updater error:", err);
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("window-all-closed", () => {
  killAllJobs();
  if (process.platform !== "darwin") {
    app.quit();
  }
});

app.on("will-quit", () => {
  const { globalShortcut } = require("electron");
  globalShortcut.unregisterAll();
});
