const { contextBridge, ipcRenderer } = require("electron");

function subscribe(channel, callback) {
  const handler = (_event, payload) => callback(payload);
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
}

const crmBridge = {
  sync: () => ipcRenderer.invoke("crm:sync"),
  getLeads: (filters) => ipcRenderer.invoke("crm:getLeads", filters || {}),
  getDetail: (id) =>
    ipcRenderer.invoke("crm:getDetail", typeof id === "object" ? id : { id }),
  updateStatus: (id, status) =>
    ipcRenderer.invoke("crm:updateStatus", { id, status }),
  addNote: (id, text) => ipcRenderer.invoke("crm:addNote", { id, text }),
  addReply: (id, text) => ipcRenderer.invoke("crm:addReply", { id, text }),
  setReminder: (id, text, due) =>
    ipcRenderer.invoke("crm:setReminder", { id, text, due }),
  getReminders: () => ipcRenderer.invoke("crm:getReminders"),
  markReminderDone: (id) =>
    ipcRenderer.invoke("crm:markReminderDone", { id }),
  getStats: () => ipcRenderer.invoke("crm:getStats"),
  getAuditScore: (payload) =>
    ipcRenderer.invoke(
      "crm:getAuditScore",
      typeof payload === "object" ? payload || {} : { id: payload }
    ),
  startScheduler: () => ipcRenderer.invoke("crm:start-scheduler"),
  stopScheduler: () => ipcRenderer.send("crm:stop-scheduler"),
};

const campaignBridge = {
  create: (payload) => ipcRenderer.invoke("campaign:create", payload || {}),
  list: (payload) => ipcRenderer.invoke("campaign:list", payload || {}),
  get: (id) =>
    ipcRenderer.invoke(
      "campaign:get",
      typeof id === "object" ? id : { id }
    ),
  archive: (id) =>
    ipcRenderer.invoke(
      "campaign:archive",
      typeof id === "object" ? id : { id }
    ),
  getProgress: (campaignId) =>
    ipcRenderer.invoke(
      "campaign:getProgress",
      typeof campaignId === "object"
        ? campaignId || {}
        : { campaignId }
    ),
};

const retentionBridge = {
  sync: () => ipcRenderer.invoke("retention:sync"),
  getAll: (filters) => ipcRenderer.invoke("retention:getAll", filters || {}),
  getDue: () => ipcRenderer.invoke("retention:getDue"),
  logTouchpoint: (id, type, notes) =>
    ipcRenderer.invoke("retention:logTouchpoint", { id, type, notes }),
  setFollowup: (id, date, notes) =>
    ipcRenderer.invoke("retention:setFollowup", { id, date, notes }),
  getUpsellSuggestion: (id) =>
    ipcRenderer.invoke("retention:getUpsellSuggestion", { id }),
  getStats: () => ipcRenderer.invoke("retention:getStats"),
  markChurned: (id) => ipcRenderer.invoke("retention:markChurned", { id }),
  getDetail: (id) => ipcRenderer.invoke("retention:getDetail", { id }),
  setWork: (id, text) => ipcRenderer.invoke("retention:setWork", { id, text }),
  startScheduler: () => ipcRenderer.invoke("retention:start-scheduler"),
};

const inboundBridge = {
  start: () => ipcRenderer.invoke("inbound:start"),
  stop: () => ipcRenderer.invoke("inbound:stop"),
  checkStatus: () => ipcRenderer.invoke("inbound:checkStatus"),
  getAll: (filters) => ipcRenderer.invoke("inbound:getAll", filters || {}),
  getStats: () => ipcRenderer.invoke("inbound:getStats"),
  retry: (id) => ipcRenderer.invoke("inbound:retry", { id }),
  getDetail: (id) => ipcRenderer.invoke("inbound:getDetail", { id }),
  test: (payload) => ipcRenderer.invoke("inbound:test", payload || {}),
};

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
  outreachGetAll: () => ipcRenderer.invoke("outreach:getAll"),
  checkLeadEngineUnlocks: (config) =>
    ipcRenderer.invoke("lead-engine:check-unlocks", config || {}),
  getMasterFolder: () => ipcRenderer.invoke("config:getMasterFolder"),
  setMasterFolder: (pathOrConfig) =>
    ipcRenderer.invoke(
      "config:setMasterFolder",
      typeof pathOrConfig === "string"
        ? { path: pathOrConfig }
        : pathOrConfig || {}
    ),
  bootstrapMasterFolder: () => ipcRenderer.invoke("config:bootstrap"),
  onMasterFolderNotice: (cb) => subscribe("master-folder-notice", cb),
  setZohoPassword: (password) =>
    ipcRenderer.invoke(
      "settings:setZohoPassword",
      typeof password === "string" ? { password } : password || {}
    ),
  getZohoPassword: () => ipcRenderer.invoke("settings:getZohoPassword"),
  setResendApiKey: (apiKey) =>
    ipcRenderer.invoke(
      "settings:setResendApiKey",
      typeof apiKey === "string" ? { apiKey } : apiKey || {}
    ),
  getResendApiKey: () => ipcRenderer.invoke("settings:getResendApiKey"),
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
  crm: crmBridge,
  crmSync: () => crmBridge.sync(),
  crmGetLeads: (filters) => crmBridge.getLeads(filters),
  crmGetDetail: (id) => crmBridge.getDetail(id),
  crmUpdateStatus: (id, status) => crmBridge.updateStatus(id, status),
  crmAddNote: (id, text) => crmBridge.addNote(id, text),
  crmAddReply: (id, text) => crmBridge.addReply(id, text),
  crmSetReminder: (id, text, due) => crmBridge.setReminder(id, text, due),
  crmGetReminders: () => crmBridge.getReminders(),
  crmMarkReminderDone: (id) => crmBridge.markReminderDone(id),
  crmGetStats: () => crmBridge.getStats(),
  onCrmLog: (cb) => subscribe("crm-log", cb),
  onCrmResult: (cb) => subscribe("crm-result", cb),
  campaign: campaignBridge,
  campaignCreate: (payload) => campaignBridge.create(payload),
  campaignList: (payload) => campaignBridge.list(payload),
  campaignGet: (id) => campaignBridge.get(id),
  campaignArchive: (id) => campaignBridge.archive(id),
  getCampaignProgress: (campaignId) => campaignBridge.getProgress(campaignId),
  onCampaignLog: (cb) => subscribe("campaign-log", cb),
  onCampaignResult: (cb) => subscribe("campaign-result", cb),
  retention: retentionBridge,
  onRetentionLog: (cb) => subscribe("retention-log", cb),
  onRetentionResult: (cb) => subscribe("retention-result", cb),
  inbound: inboundBridge,
  onInboundLog: (cb) => subscribe("inbound-log", cb),
  onInboundResult: (cb) => subscribe("inbound-result", cb),
  onInboundHealth: (cb) => subscribe("inbound-health", cb),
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

contextBridge.exposeInMainWorld("electronAPI", {
  crm: crmBridge,
  campaign: campaignBridge,
  retention: retentionBridge,
  inbound: inboundBridge,
});
