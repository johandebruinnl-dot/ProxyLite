"use strict";

let profile = null;
let validationTimer = null;
let capabilities = null;

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? "").replace(/[&<>'"]/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"})[char]);
const csv = (value) => String(value || "").split(",").map((item) => item.trim()).filter(Boolean);
const uniqueId = () => `lab-net-${Date.now()}-${Math.floor(Math.random() * 1000)}`;

function networkTemplate(item, index) {
  const dhcp = item.dhcp || {};
  return `
    <article class="subcard network-row" data-id="${esc(item.id)}">
      <div class="subcard-header">
        <div class="subcard-title"><span class="interface-tag">eth${index + 1}</span><strong>${esc(item.name || `Isolated network ${index + 1}`)}</strong></div>
        <button class="button danger remove-network" type="button" ${profile.isolatedNetworks.length === 1 ? "disabled" : ""}>Remove</button>
      </div>
      <div class="field-grid four">
        <label>Name<input class="network-name" value="${esc(item.name)}" autocomplete="off"></label>
        <label>Gateway IP<input class="network-gateway" value="${esc(item.gatewayIp)}" inputmode="decimal"></label>
        <label>Prefix<input class="network-prefix" type="number" min="1" max="30" value="${esc(item.prefix)}"></label>
        <label>Masquerade network<input class="network-masquerade" value="${esc(item.masqueradeCidr)}" placeholder="172.31.10.0/24"></label>
      </div>
      <div class="dhcp-panel">
        <label class="inline-check"><input class="dhcp-enabled" type="checkbox" ${dhcp.enabled ? "checked" : ""}> Enable DHCP on eth${index + 1}</label>
        <div class="field-grid three dhcp-fields ${dhcp.enabled ? "" : "hidden"}">
          <label>Pool start<input class="dhcp-start" value="${esc(dhcp.start)}" inputmode="decimal"></label>
          <label>Pool end<input class="dhcp-end" value="${esc(dhcp.end)}" inputmode="decimal"></label>
          <label>DNS servers <span class="optional">comma-separated</span><input class="dhcp-dns" value="${esc((dhcp.dnsServers || []).join(", "))}"></label>
        </div>
      </div>
    </article>`;
}

function pinholeTemplate(item, index) {
  const options = profile.isolatedNetworks.map((network, networkIndex) =>
    `<option value="${esc(network.id)}" ${network.id === item.networkId ? "selected" : ""}>eth${networkIndex + 1} · ${esc(network.name)}</option>`
  ).join("");
  return `
    <article class="subcard pinhole-row">
      <div class="subcard-header">
        <div class="subcard-title"><span class="interface-tag">NAT</span><strong>${esc(item.name || `Pinhole ${index + 1}`)}</strong></div>
        <button class="button danger remove-pinhole" type="button">Remove</button>
      </div>
      <div class="field-grid three">
        <label>Label<input class="pinhole-name" value="${esc(item.name)}" autocomplete="off"></label>
        <label>Isolated network<select class="pinhole-network">${options}</select></label>
        <span></span>
        <label>Isolated VM IP<input class="pinhole-isolated" value="${esc(item.isolatedIp)}" inputmode="decimal" placeholder="172.20.10.99"></label>
        <label>External access IP<input class="pinhole-access" value="${esc(item.accessIp)}" inputmode="decimal" placeholder="10.20.0.99"></label>
      </div>
    </article>`;
}

function render(nextProfile) {
  profile = structuredClone(nextProfile);
  $("#hostname").value = profile.hostname || "";
  $("#domain").value = profile.domain || "";
  $("#dns-servers").value = (profile.dnsServers || []).join(", ");
  const mode = profile.external?.mode || "dhcp";
  document.querySelector(`input[name="external-mode"][value="${mode}"]`).checked = true;
  $("#external-ip").value = profile.external?.ip || "";
  $("#external-prefix").value = profile.external?.prefix ?? 24;
  $("#external-gateway").value = profile.external?.gateway || "";
  $("#external-static").classList.toggle("hidden", mode !== "static");
  $("#route-internal").checked = Boolean(profile.routeInternal);
  $("#networks").innerHTML = profile.isolatedNetworks.map(networkTemplate).join("");
  $("#pinholes").innerHTML = (profile.pinholes || []).map(pinholeTemplate).join("");
  $("#empty-pinholes").classList.toggle("hidden", Boolean(profile.pinholes?.length));
  refreshSummary();
  if (capabilities) renderDeploymentFields();
  scheduleValidation();
}

function readProfile() {
  const current = {
    profileVersion: 1,
    hostname: $("#hostname").value.trim(),
    domain: $("#domain").value.trim(),
    dnsServers: csv($("#dns-servers").value),
    external: {
      mode: document.querySelector('input[name="external-mode"]:checked')?.value || "dhcp",
      ip: $("#external-ip").value.trim(),
      prefix: Number($("#external-prefix").value),
      gateway: $("#external-gateway").value.trim(),
    },
    routeInternal: $("#route-internal").checked,
    isolatedNetworks: [...document.querySelectorAll(".network-row")].map((row) => ({
      id: row.dataset.id,
      name: row.querySelector(".network-name").value.trim(),
      gatewayIp: row.querySelector(".network-gateway").value.trim(),
      prefix: Number(row.querySelector(".network-prefix").value),
      masqueradeCidr: row.querySelector(".network-masquerade").value.trim(),
      dhcp: {
        enabled: row.querySelector(".dhcp-enabled").checked,
        start: row.querySelector(".dhcp-start").value.trim(),
        end: row.querySelector(".dhcp-end").value.trim(),
        dnsServers: csv(row.querySelector(".dhcp-dns").value),
      },
    })),
    pinholes: [...document.querySelectorAll(".pinhole-row")].map((row, index) => ({
      name: row.querySelector(".pinhole-name").value.trim() || `Pinhole ${index + 1}`,
      networkId: row.querySelector(".pinhole-network").value,
      isolatedIp: row.querySelector(".pinhole-isolated").value.trim(),
      accessIp: row.querySelector(".pinhole-access").value.trim(),
    })),
  };
  profile = current;
  return current;
}

function refreshSummary() {
  const current = readProfile();
  $("#summary-external").textContent = current.external.mode === "dhcp" ? "DHCP on eth0" : `${current.external.ip || "unset"}/${current.external.prefix}`;
  $("#summary-networks").textContent = String(current.isolatedNetworks.length);
  $("#summary-pinholes").textContent = String(current.pinholes.length);
}

function showMessages(selector, messages) {
  const box = $(selector);
  box.classList.toggle("hidden", !messages?.length);
  box.innerHTML = messages?.length ? `<ul>${messages.map((message) => `<li>${esc(message)}</li>`).join("")}</ul>` : "";
}

function routeMarkup(routes) {
  if (!routes.length) return '<div class="empty-state">No masquerade routes generated.</div>';
  return routes.map((route) => `
    <div class="route">
      <div><strong>${esc(route.network)}</strong><small> · ${esc(route.destination)}</small><code>${esc(route.windows)}</code><code>${esc(route.linux)}</code></div>
      <button class="button ghost copy-route" data-command="${esc(route.windows)}" type="button">Copy Windows</button>
    </div>`).join("");
}

async function validate({quiet = false} = {}) {
  const badge = $("#validation-badge");
  badge.className = "badge checking";
  badge.textContent = "Checking…";
  refreshSummary();
  try {
    const response = await fetch("/api/validate", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(profile)});
    const result = await response.json();
    if (!response.ok) throw result;
    profile = result.profile;
    badge.className = "badge valid";
    badge.textContent = "Valid";
    showMessages("#errors", []);
    showMessages("#warnings", result.warnings);
    $("#routes").innerHTML = routeMarkup(result.routes);
    $("#xml-preview").textContent = result.xml;
    if (!quiet) notify("Configuration is valid and ready to export.");
    return true;
  } catch (result) {
    badge.className = "badge invalid";
    badge.textContent = "Needs attention";
    showMessages("#errors", result.errors || ["Could not validate the configuration."]);
    showMessages("#warnings", []);
    $("#routes").innerHTML = "";
    return false;
  }
}

function scheduleValidation() {
  clearTimeout(validationTimer);
  validationTimer = setTimeout(() => validate({quiet: true}), 450);
}

function notify(message) {
  const notice = $("#notice");
  notice.textContent = message;
  notice.classList.remove("hidden");
  clearTimeout(notice.hideTimer);
  notice.hideTimer = setTimeout(() => notice.classList.add("hidden"), 3500);
}

function download(blob, filename) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

$("#config-form").addEventListener("input", (event) => {
  if (event.target.matches('input[name="external-mode"]')) {
    $("#external-static").classList.toggle("hidden", event.target.value !== "static");
  }
  if (event.target.matches(".dhcp-enabled")) {
    event.target.closest(".network-row").querySelector(".dhcp-fields").classList.toggle("hidden", !event.target.checked);
  }
  if (event.target.matches(".network-name, .pinhole-name")) {
    const card = event.target.closest(".subcard");
    card.querySelector(".subcard-title strong").textContent = event.target.value || "Unnamed";
  }
  refreshSummary();
  scheduleValidation();
});

$("#add-network").addEventListener("click", () => {
  const current = readProfile();
  if (current.isolatedNetworks.length >= 9) return notify("The appliance supports at most nine isolated vNICs.");
  const index = current.isolatedNetworks.length + 1;
  current.isolatedNetworks.push({
    id: uniqueId(), name: `Isolated network ${index}`, gatewayIp: `172.20.${index}.1`, prefix: 24,
    masqueradeCidr: `172.31.${index}.0/24`,
    dhcp: {enabled: false, start: `172.20.${index}.100`, end: `172.20.${index}.199`, dnsServers: []},
  });
  render(current);
});

$("#networks").addEventListener("click", (event) => {
  const button = event.target.closest(".remove-network");
  if (!button) return;
  const current = readProfile();
  const id = button.closest(".network-row").dataset.id;
  current.isolatedNetworks = current.isolatedNetworks.filter((item) => item.id !== id);
  current.pinholes = current.pinholes.filter((item) => item.networkId !== id);
  render(current);
});

$("#add-pinhole").addEventListener("click", () => {
  const current = readProfile();
  if (!current.isolatedNetworks.length) return notify("Add an isolated network first.");
  current.pinholes.push({name: `Pinhole ${current.pinholes.length + 1}`, networkId: current.isolatedNetworks[0].id, isolatedIp: "", accessIp: ""});
  render(current);
});

$("#pinholes").addEventListener("click", (event) => {
  const button = event.target.closest(".remove-pinhole");
  if (!button) return;
  const current = readProfile();
  const index = [...document.querySelectorAll(".pinhole-row")].indexOf(button.closest(".pinhole-row"));
  current.pinholes.splice(index, 1);
  render(current);
});

$("#routes").addEventListener("click", async (event) => {
  const button = event.target.closest(".copy-route");
  if (!button) return;
  await navigator.clipboard.writeText(button.dataset.command);
  notify("Route command copied.");
});

$("#validate-button").addEventListener("click", () => validate());

$("#export-button").addEventListener("click", async () => {
  readProfile();
  if (!(await validate({quiet: true}))) return notify("Fix the validation errors before exporting.");
  const response = await fetch("/api/export", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(profile)});
  if (!response.ok) {
    const result = await response.json();
    showMessages("#errors", result.errors || ["Export failed."]);
    return;
  }
  download(await response.blob(), "config.vfd");
  notify(`config.vfd downloaded · SHA-256 ${response.headers.get("X-Config-SHA256")?.slice(0, 12) || "generated"}…`);
});

$("#save-profile-button").addEventListener("click", () => {
  const content = JSON.stringify(readProfile(), null, 2);
  download(new Blob([content], {type: "application/json"}), `${profile.hostname || "proxy-appliance"}.json`);
  notify("Editable JSON profile saved.");
});

$("#import-button").addEventListener("click", () => $("#file-input").click());
$("#file-input").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.name.toLowerCase().endsWith(".json")) {
      render(JSON.parse(await file.text()));
      notify("Profile imported. Validate before export.");
    } else {
      const response = await fetch("/api/import", {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: await file.arrayBuffer()});
      const result = await response.json();
      if (!response.ok) throw result;
      render(result.profile);
      showMessages("#warnings", result.warnings);
      notify("Appliance configuration imported; embedded credentials were discarded.");
    }
  } catch (result) {
    showMessages("#errors", result.errors || ["The selected file could not be imported."]);
  } finally {
    event.target.value = "";
  }
});

function capabilityMarkup(label, available, detail) {
  return `<div class="capability ${available ? "available" : ""}"><span>${esc(label)}<br><small>${esc(detail)}</small></span></div>`;
}

async function loadCapabilities() {
  try {
    capabilities = await fetch("/api/deploy/capabilities").then((response) => response.json());
    $("#capability-strip").innerHTML = [
      capabilityMarkup("Workstation", capabilities.workstation.available, capabilities.workstation.available ? "vmrun ready" : "not detected"),
      capabilityMarkup("Hyper-V", capabilities.hyperv.available, capabilities.hyperv.available ? `${capabilities.hyperv.switches.length} switch(es)` : "not enabled"),
      capabilityMarkup("Proxmox", capabilities.proxmox.available, capabilities.proxmox.available ? "SSH tools ready" : "SSH tools missing"),
      capabilityMarkup("ESXi", capabilities.esxi.available, capabilities.esxi.available ? "govc ready" : "govc required"),
    ].join("");
    if (!$("#deploy-iso").value && capabilities.isoPath) $("#deploy-iso").value = capabilities.isoPath;
    renderDeploymentFields();
  } catch {
    $("#capability-strip").innerHTML = '<div class="messages error">Could not inspect deployment prerequisites.</div>';
  }
}

function selectOrInput(id, values, selected, placeholder = "Network name") {
  if (values?.length) {
    return `<select id="${id}">${values.map((value) => `<option value="${esc(value)}" ${value === selected ? "selected" : ""}>${esc(value)}</option>`).join("")}</select>`;
  }
  return `<input id="${id}" value="${esc(selected || "")}" placeholder="${esc(placeholder)}" autocomplete="off">`;
}

function mappingRows(target, externalDefault, isolatedDefault, choices = []) {
  const externalInput = target === "workstation"
    ? `<select id="deploy-external-network">
        <option value="nat" ${externalDefault === "nat" ? "selected" : ""}>NAT (recommended for testing)</option>
        <option value="bridged" ${externalDefault === "bridged" ? "selected" : ""}>Bridged</option>
        <option value="hostonly" ${externalDefault === "hostonly" ? "selected" : ""}>Default host-only</option>
        ${(choices || []).map((item) => `<option value="${esc(item)}">Custom ${esc(item)}</option>`).join("")}
      </select>`
    : selectOrInput("deploy-external-network", choices, externalDefault, target === "hyperv" ? "External vSwitch" : "External bridge / port group");
  const rows = [`<div class="network-map-row"><span class="mapping-role"><strong>eth0</strong><br>External</span><label>Appliance side<span class="optional"> production/front</span>${externalInput}</label><label>Purpose<input value="Production / external access" disabled></label></div>`];
  profile.isolatedNetworks.forEach((network, index) => {
    const defaultValue = Array.isArray(isolatedDefault) ? isolatedDefault[index] || "" : isolatedDefault;
    const input = choices?.length
      ? `<select class="deploy-isolated-network">${choices.map((value) => `<option value="${esc(value)}" ${value === defaultValue ? "selected" : ""}>${esc(value)}</option>`).join("")}</select>`
      : `<input class="deploy-isolated-network" value="${esc(defaultValue || "")}" placeholder="Isolated switch / bridge / port group">`;
    rows.push(`<div class="network-map-row"><span class="mapping-role"><strong>eth${index + 1}</strong><br>Isolated</span><label>Hypervisor network${input}</label><label>Appliance network<input value="${esc(network.name)} · ${esc(network.gatewayIp)}/${esc(network.prefix)}" disabled></label></div>`);
  });
  return `<div class="network-mapping">${rows.join("")}</div>`;
}

function renderDeploymentFields() {
  if (!profile || !capabilities) return;
  const target = $("#deploy-target").value;
  const vmnets = capabilities.workstation.networks.map((item) => item.name);
  const switches = capabilities.hyperv.switches || [];
  let html = "";
  if (target === "workstation") {
    html = `<div class="target-panel"><h3>VMware Workstation</h3><p>Creates a diskless VMX, copies the ISO/VFD beside it, and starts it through <code>vmrun</code>. Use VMnet8/NAT outside and a host-only VMnet inside for a contained first test.</p>
      <div class="field-grid two"><label>VM output root <span class="optional">optional</span><input id="deploy-output" placeholder="Documents\\ProxyApplianceVMs"></label><label>Run mode<input value="Headless (nogui)" disabled></label></div>
      ${mappingRows(target, "nat", profile.isolatedNetworks.map(() => vmnets.includes("VMnet1") ? "VMnet1" : vmnets[0] || "hostonly"), vmnets)}</div>`;
  } else if (target === "hyperv") {
    html = `<div class="target-panel"><h3>Microsoft Hyper-V</h3><p>Creates a Generation 1 VM with no hard disk. Run the executable elevated when using direct deployment.</p>
      <div class="field-grid two"><label>VM output root <span class="optional">optional</span><input id="deploy-output" placeholder="Documents\\ProxyApplianceVMs"></label><label>Firmware<input value="Generation 1 BIOS" disabled></label></div>
      ${mappingRows(target, switches[0] || "", profile.isolatedNetworks.map((_, index) => switches[index + 1] || ""), switches)}</div>`;
  } else if (target === "proxmox") {
    html = `<div class="target-panel"><h3>Proxmox VE over SSH</h3><p>Uses key-based OpenSSH, uploads a self-contained staging directory, creates a SeaBIOS QEMU VM with e1000 NICs, and attaches the VFD through QEMU's floppy drive argument.</p>
      <div class="field-grid four"><label>Host<input id="deploy-host" placeholder="pve.example.com"></label><label>SSH user<input id="deploy-username" value="root"></label><label>Port<input id="deploy-port" type="number" value="22"></label><label>VMID<input id="deploy-vmid" type="number" min="100" value="9001"></label><label>ISO storage<input id="deploy-iso-storage" value="local"></label></div>
      ${mappingRows(target, "vmbr0", profile.isolatedNetworks.map((_, index) => `vmbr${index + 1}`))}</div>`;
  } else {
    html = `<div class="target-panel"><h3>VMware ESXi / vCenter through govc</h3><p>Uploads media to a datastore, creates a BIOS VM, adds e1000 NICs and native virtual floppy/CD devices, then powers it on. Passwords remain in memory only.</p>
      <div class="field-grid four"><label>Endpoint<input id="deploy-host" placeholder="https://esxi.example.com/sdk"></label><label>Username<input id="deploy-username" placeholder="root"></label><label>Password<input id="deploy-password" type="password" autocomplete="new-password"></label><label>Datastore<input id="deploy-datastore" value="datastore1"></label></div>
      <label class="inline-check"><input id="deploy-insecure" type="checkbox"> Allow an untrusted/self-signed TLS certificate</label>
      ${mappingRows(target, "VM Network", profile.isolatedNetworks.map((_, index) => `Isolated Network ${index + 1}`))}</div>`;
  }
  $("#deploy-target-fields").innerHTML = html;
}

function readDeployment() {
  const target = $("#deploy-target").value;
  const settings = {
    target,
    name: $("#deploy-name").value.trim(),
    memoryMb: Number($("#deploy-memory").value),
    isoPath: $("#deploy-iso").value.trim(),
    externalNetwork: $("#deploy-external-network")?.value.trim() || "",
    isolatedNetworks: [...document.querySelectorAll(".deploy-isolated-network")].map((input) => input.value.trim()),
    confirmation: $("#deploy-confirmation").value,
  };
  const output = $("#deploy-output")?.value.trim();
  if (output) settings.outputDirectory = output;
  if (target === "proxmox") Object.assign(settings, {
    host: $("#deploy-host").value.trim(), username: $("#deploy-username").value.trim(),
    port: Number($("#deploy-port").value), vmid: Number($("#deploy-vmid").value), isoStorage: $("#deploy-iso-storage").value.trim(),
  });
  if (target === "esxi") Object.assign(settings, {
    host: $("#deploy-host").value.trim(), username: $("#deploy-username").value.trim(), password: $("#deploy-password").value,
    datastore: $("#deploy-datastore").value.trim(), insecure: $("#deploy-insecure").checked,
  });
  return settings;
}

function deploymentPayload(includeConfirmation = false) {
  const deployment = readDeployment();
  if (!includeConfirmation) delete deployment.confirmation;
  const isoPath = deployment.isoPath;
  delete deployment.isoPath;
  return {profile: readProfile(), deployment, isoPath};
}

function renderPlan(result, heading = "Deployment plan") {
  const box = $("#deployment-result");
  box.classList.remove("hidden");
  const actions = result.actions || result.plan?.actions || [];
  const details = result.details || [];
  box.innerHTML = `<h3>${esc(heading)}</h3>
    ${actions.length ? `<ol>${actions.map((item) => `<li>${esc(item)}</li>`).join("")}</ol>` : ""}
    ${details.length ? `<h4>Command output</h4><ul>${details.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>` : ""}
    ${result.outputDirectory ? `<p><strong>Artifacts:</strong> <code>${esc(result.outputDirectory)}</code></p>` : ""}
    ${result.vmxPath ? `<p><strong>VMX:</strong> <code>${esc(result.vmxPath)}</code></p>` : ""}`;
}

function setDeploymentBusy(busy) {
  ["#preview-deployment", "#download-bundle", "#run-deployment"].forEach((selector) => $(selector).disabled = busy);
}

async function deploymentRequest(path, includeConfirmation = false) {
  showMessages("#deployment-errors", []);
  showMessages("#deployment-warnings", []);
  setDeploymentBusy(true);
  try {
    const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(deploymentPayload(includeConfirmation))});
    if (path.endsWith("/bundle") && response.ok) {
      const disposition = response.headers.get("Content-Disposition") || "";
      const filename = disposition.match(/filename="([^"]+)"/)?.[1] || "proxy-appliance-deployment.zip";
      download(await response.blob(), filename);
      notify(`Deployment bundle downloaded · SHA-256 ${response.headers.get("X-Bundle-SHA256")?.slice(0, 12) || "created"}…`);
      return null;
    }
    const result = await response.json();
    if (!response.ok) throw result;
    showMessages("#deployment-warnings", result.warnings || result.plan?.warnings || []);
    return result;
  } catch (result) {
    showMessages("#deployment-errors", [...(result.errors || ["Deployment request failed."]), ...(result.details || [])]);
    return null;
  } finally {
    setDeploymentBusy(false);
  }
}

$("#deploy-target").addEventListener("change", renderDeploymentFields);
$("#deploy-name").addEventListener("input", () => {
  $("#confirmation-phrase").textContent = `DEPLOY ${$("#deploy-name").value.trim() || "<VM name>"}`;
});
$("#refresh-capabilities").addEventListener("click", loadCapabilities);
$("#preview-deployment").addEventListener("click", async () => {
  const result = await deploymentRequest("/api/deploy/plan");
  if (result) renderPlan(result);
});
$("#download-bundle").addEventListener("click", () => deploymentRequest("/api/deploy/bundle"));
$("#run-deployment").addEventListener("click", async () => {
  const result = await deploymentRequest("/api/deploy/run", true);
  if (result) {
    renderPlan(result, result.running === false ? "VM created but not detected as running" : "Appliance VM deployed");
    notify("Deployment completed. Review the command output and test the appliance route.");
  }
});

fetch("/api/default")
  .then((response) => response.json())
  .then((result) => render(result.profile))
  .catch(() => showMessages("#errors", ["Could not load the default profile. Restart the configurator."]));
loadCapabilities();
