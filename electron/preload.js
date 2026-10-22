const { contextBridge, ipcRenderer } = require("electron");

function subscribe(channel, callback) {
  const handler = (_event, payload) => callback(payload);
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
}

contextBridge.exposeInMainWorld("sentivo", {
  runScraper: (config) => ipcRenderer.invoke("run-scraper", config),
  stopScraper: () => ipcRenderer.invoke("stop-scraper"),
  runConverter: (config) => ipcRenderer.invoke("run-converter", config),
  stopConverter: () => ipcRenderer.invoke("stop-converter"),
  runAuditor: (config) => ipcRenderer.invoke("run-auditor", config),
  stopAuditor: () => ipcRenderer.invoke("stop-auditor"),
  runUpload: (config) => ipcRenderer.invoke("run-upload", config),
  stopUpload: () => ipcRenderer.invoke("stop-upload"),
  browseFolder: () => ipcRenderer.invoke("browse-folder"),
  browseFile: (options) => ipcRenderer.invoke("browse-file", options || {}),
  saveFile: (options) => ipcRenderer.invoke("save-file", options),
  openPath: (targetPath) => ipcRenderer.invoke("open-path", targetPath),
  copyFile: (source, destination) =>
    ipcRenderer.invoke("copy-file", { source, destination }),
  analyseCsvMerger: (payload) =>
    ipcRenderer.invoke("csv-merger:analyse", payload),
  runCsvMerger: (payload) => ipcRenderer.invoke("csv-merger:merge", payload),
  openCsvMergerFolder: (folderPath) =>
    ipcRenderer.invoke("csv-merger:open-folder", folderPath),
  readClients: () => ipcRenderer.invoke("invoices:read-clients"),
  writeClients: (clients) => ipcRenderer.invoke("invoices:write-clients", clients),
  readInvoices: () => ipcRenderer.invoke("invoices:read-invoices"),
  writeInvoices: (invoices) =>
    ipcRenderer.invoke("invoices:write-invoices", invoices),
  readInvoiceSettings: () => ipcRenderer.invoke("invoices:read-settings"),
  writeInvoiceSettings: (settings) =>
    ipcRenderer.invoke("invoices:write-settings", settings),
  exportInvoicePdf: (invoice) =>
    ipcRenderer.invoke("invoices:export-pdf", invoice),
  readExpenses: () => ipcRenderer.invoke("expenses:read"),
  writeExpenses: (expenses) => ipcRenderer.invoke("expenses:write", expenses),
  exportExpensesCsv: (payload) =>
    ipcRenderer.invoke("expenses:export-csv", payload),
  exportExpensesPdf: (payload) =>
    ipcRenderer.invoke("expenses:export-pdf", payload),
  selectResizerFolder: () => ipcRenderer.invoke("image-resizer:select-folder"),
  selectResizerFiles: () => ipcRenderer.invoke("image-resizer:select-files"),
  startImageResizer: (config) => ipcRenderer.invoke("image-resizer:start", config),
  stopImageResizer: () => ipcRenderer.invoke("image-resizer:stop"),
  openResizerFolder: (folderPath) =>
    ipcRenderer.invoke("image-resizer:open-folder", folderPath),
  onLogLine: (callback) => subscribe("log-line", callback),
  onScraperDone: (callback) => subscribe("scraper-done", callback),
  onConverterLogLine: (callback) => subscribe("converter-log-line", callback),
  onConverterDone: (callback) => subscribe("converter-done", callback),
  onAuditorLogLine: (callback) => subscribe("auditor-log-line", callback),
  onAuditorDone: (callback) => subscribe("auditor-done", callback),
  onUploadLogLine: (callback) => subscribe("upload-log-line", callback),
  onUploadDone: (callback) => subscribe("upload-done", callback),
  onMergerLogLine: (callback) => subscribe("merger-log-line", callback),
  onMergerDone: (callback) => subscribe("merger-done", callback),
  onResizerLogLine: (callback) => subscribe("image-resizer:log-line", callback),
  onResizerProgress: (callback) => subscribe("image-resizer:progress", callback),
  onResizerDone: (callback) => subscribe("image-resizer:done", callback),
  checkRobotsSitemap: (config) =>
    ipcRenderer.invoke("robots-sitemap:check", config),
  stopRobotsSitemap: () => ipcRenderer.invoke("robots-sitemap:stop"),
  exportRobotsSitemapCsv: (payload) =>
    ipcRenderer.invoke("robots-sitemap:export-csv", payload),
  onRobotsSitemapLogLine: (callback) =>
    subscribe("robots-sitemap:log-line", callback),
  onRobotsSitemapEvent: (callback) =>
    subscribe("robots-sitemap:event", callback),
  onRobotsSitemapDone: (callback) =>
    subscribe("robots-sitemap:done", callback),
  runLeadFinder: (config) => ipcRenderer.invoke("run-lead-finder", config),
  stopLeadFinder: () => ipcRenderer.send("stop-lead-finder"),
  onLeadFinderLog: (cb) => subscribe("lead-finder-log", cb),
  onLeadFinderCaptcha: (cb) => subscribe("lead-finder-captcha", cb),
  onLeadFinderCaptchaDone: (cb) => subscribe("lead-finder-captcha-done", cb),
  onLeadFinderResult: (cb) => subscribe("lead-finder-result", cb),
  onLeadFinderDone: (cb) => subscribe("lead-finder-done", cb),
  runLeadAuditor: (config) => ipcRenderer.invoke("run-lead-auditor", config),
  stopLeadAuditor: () => ipcRenderer.send("stop-lead-auditor"),
  onLeadAuditorLog: (cb) => subscribe("lead-auditor-log", cb),
  onLeadAuditorResult: (cb) => subscribe("lead-auditor-result", cb),
  onLeadAuditorProgress: (cb) => subscribe("lead-auditor-progress", cb),
  onLeadAuditorDone: (cb) => subscribe("lead-auditor-done", cb),
  runProposalGenerator: (config) =>
    ipcRenderer.invoke("run-proposal-generator", config),
  stopProposalGenerator: () => ipcRenderer.send("stop-proposal-generator"),
  onProposalLog: (cb) => subscribe("proposal-log", cb),
  onProposalResult: (cb) => subscribe("proposal-result", cb),
  onProposalProgress: (cb) => subscribe("proposal-progress", cb),
  onProposalDone: (cb) => subscribe("proposal-done", cb),
  outreachAdd: (config) => ipcRenderer.invoke("outreach:add", config),
  outreachStatus: () => ipcRenderer.invoke("outreach:status"),
  outreachProcess: () => ipcRenderer.invoke("outreach:process"),
  outreachPause: (id) => ipcRenderer.invoke("outreach:pause", { id }),
  outreachResume: (id) => ipcRenderer.invoke("outreach:resume", { id }),
  outreachStartScheduler: () => ipcRenderer.invoke("outreach:start-scheduler"),
  outreachStopScheduler: () => ipcRenderer.send("outreach:stop-scheduler"),
  onOutreachLog: (cb) => subscribe("outreach-log", cb),
  onOutreachResult: (cb) => subscribe("outreach-result", cb),
  onOutreachSchedulerStarted: (cb) =>
    subscribe("outreach-scheduler-started", cb),
  onOutreachSchedulerDone: (cb) => subscribe("outreach-scheduler-done", cb),
  runStoreAuditor: (config) => ipcRenderer.invoke("run-store-auditor", config),
  stopStoreAuditor: () => ipcRenderer.send("stop-store-auditor"),
  onStoreAuditorLog: (cb) => subscribe("store-auditor-log", cb),
  onStoreAuditorResult: (cb) => subscribe("store-auditor-result", cb),
  onStoreAuditorDone: (cb) => subscribe("store-auditor-done", cb),
  generateLetterhead: (config) =>
    ipcRenderer.invoke("documents:letterhead", config),
  generateExperienceLetter: (config) =>
    ipcRenderer.invoke("documents:experience-letter", config),
  applyStamp: (config) => ipcRenderer.invoke("documents:stamp", config),
  stopDocuments: () => ipcRenderer.send("documents:stop"),
  onDocumentsResult: (cb) => subscribe("documents-result", cb),
  onDocumentsError: (cb) => subscribe("documents-error", cb),
  onDocumentsLog: (cb) => subscribe("documents-log", cb),
});
