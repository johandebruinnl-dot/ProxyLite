"use strict";

let profile = null;
let validationTimer = null;
let validationEpoch = 0;
let capabilities = null;
let dormantProxyPinholes = [];
let dormantRouterPolicy = {
  staticRoutes: [],
  firewall: {forwardPolicy: "open", rules: [], egressMasquerade: {enabled: false, sourceCidrs: [], preserveDestinationCidrs: []}},
};

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? "").replace(/[&<>'"]/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"})[char]);
const csv = (value) => String(value || "").split(",").map((item) => item.trim()).filter(Boolean);
const uniqueId = () => `lab-net-${Date.now()}-${Math.floor(Math.random() * 1000)}`;

function ipv4ToInt(value) {
  const parts = String(value || "").trim().split(".");
  if (parts.length !== 4 || parts.some((part) => !/^\d{1,3}$/.test(part) || Number(part) > 255)) return null;
  return parts.reduce((result, part) => ((result << 8) | Number(part)) >>> 0, 0);
}

function intToIpv4(value) {
  const number = Number(value) >>> 0;
  return [24, 16, 8, 0].map((shift) => (number >>> shift) & 255).join(".");
}

function subnetDetails(ip, prefixValue) {
  const address = ipv4ToInt(ip);
  const prefix = Number(prefixValue);
  if (address === null || !Number.isInteger(prefix) || prefix < 1 || prefix > 30) return null;
  const mask = (0xffffffff << (32 - prefix)) >>> 0;
  const network = (address & mask) >>> 0;
  const broadcast = (network | (~mask >>> 0)) >>> 0;
  return {address, prefix, network, broadcast, first: network + 1, last: broadcast - 1};
}

function cidrDetails(value) {
  const [ip, prefix, ...extra] = String(value || "").trim().split("/");
  if (extra.length || prefix === undefined) return null;
  return subnetDetails(ip, Number(prefix));
}

function deriveDhcpPool(gatewayIp, prefix) {
  const subnet = subnetDetails(gatewayIp, prefix);
  if (!subnet) return null;
  const usableHosts = subnet.last - subnet.first + 1;
  const preferredStart = usableHosts >= 200 ? subnet.network + 100 : subnet.first;
  let start = preferredStart;
  let end = Math.min(start + 99, subnet.last);
  if (subnet.address >= start && subnet.address <= end) {
    const hostsBefore = subnet.address - subnet.first;
    const hostsAfter = subnet.last - subnet.address;
    if (hostsAfter >= hostsBefore && subnet.address < subnet.last) {
      start = subnet.address + 1;
      end = Math.min(start + 99, subnet.last);
    } else {
      end = subnet.address - 1;
      start = Math.max(subnet.first, end - 99);
    }
  }
  if (start > end || start < subnet.first || end > subnet.last) return null;
  return {start: intToIpv4(start), end: intToIpv4(end), subnet: `${intToIpv4(subnet.network)}/${subnet.prefix}`};
}

function examplePair(network, operatingMode = "proxy") {
  const real = subnetDetails(network?.gatewayIp, network?.prefix);
  const alias = operatingMode === "proxy" ? cidrDetails(network?.masqueradeCidr) : real;
  if (!real || !alias) return null;
  const maxOffset = Math.min(real.last - real.network, alias.last - alias.network);
  let offset = Math.min(40, maxOffset);
  if (offset < 1) return null;
  if (real.network + offset === real.address) offset = Math.min(offset + 1, maxOffset);
  if (real.network + offset === real.address && offset > 1) offset -= 1;
  return {
    realHost: intToIpv4(real.network + offset),
    aliasHost: intToIpv4(alias.network + offset),
    realCidr: `${intToIpv4(real.network)}/${real.prefix}`,
  };
}

function networkTemplate(item, index) {
  const dhcp = item.dhcp || {};
  const derivedPool = deriveDhcpPool(item.gatewayIp, item.prefix);
  const useStoredPool = Boolean(dhcp.enabled && dhcp.start && dhcp.end);
  const poolStart = useStoredPool ? dhcp.start : derivedPool?.start || "";
  const poolEnd = useStoredPool ? dhcp.end : derivedPool?.end || "";
  return `
    <article class="subcard network-row" data-id="${esc(item.id)}" data-derived-start="${esc(derivedPool?.start || "")}" data-derived-end="${esc(derivedPool?.end || "")}">
      <div class="subcard-header">
        <div class="subcard-title"><span class="interface-tag">eth${index + 1}</span><strong>${esc(item.name || `Isolated network ${index + 1}`)}</strong></div>
        <button class="button danger remove-network" type="button" ${profile.isolatedNetworks.length === 1 ? "disabled" : ""}>Remove</button>
      </div>
      <div class="field-grid four">
        <label>Name<input class="network-name" value="${esc(item.name)}" autocomplete="off"></label>
        <label>Gateway IP<span class="field-help">Assigned to proxy eth${index + 1}; isolated VMs use this as their default gateway.</span><input class="network-gateway" value="${esc(item.gatewayIp)}" inputmode="decimal"></label>
        <label>Prefix<span class="field-help">Defines the real subnet shared by this proxy NIC and its private VMs.</span><input class="network-prefix" type="number" min="1" max="30" value="${esc(item.prefix)}"></label>
        <label class="masquerade-field ${profile.operatingMode === "router" ? "hidden" : ""}">Masquerade network<span class="field-help">Unique front-side alias CIDR. Do not configure these addresses on the VMs.</span><input class="network-masquerade" value="${esc(item.masqueradeCidr)}" placeholder="172.31.10.0/24"></label>
      </div>
      <div class="dhcp-panel">
        <div class="dhcp-header">
          <label class="inline-check"><input class="dhcp-enabled" type="checkbox" ${dhcp.enabled ? "checked" : ""}> Enable DHCP on eth${index + 1}</label>
          <button class="button ghost dhcp-pool-action derive-dhcp" type="button">Recalculate pool from gateway</button>
        </div>
        <small class="dhcp-derived-note">${derivedPool ? `Gateway subnet ${esc(derivedPool.subnet)} suggests ${esc(derivedPool.start)} through ${esc(derivedPool.end)}.` : "Enter a valid gateway IP and prefix to calculate a DHCP pool."}</small>
        <div class="field-grid three dhcp-fields ${dhcp.enabled ? "" : "hidden"}">
          <label>Pool start<input class="dhcp-start" value="${esc(poolStart)}" inputmode="decimal"></label>
          <label>Pool end<input class="dhcp-end" value="${esc(poolEnd)}" inputmode="decimal"></label>
          <label>DNS servers <span class="optional">comma-separated</span><input class="dhcp-dns" value="${esc((dhcp.dnsServers || []).join(", "))}"></label>
        </div>
      </div>
    </article>`;
}

function syncDhcpPool(row, {force = false} = {}) {
  const gateway = row.querySelector(".network-gateway").value.trim();
  const prefix = Number(row.querySelector(".network-prefix").value);
  const pool = deriveDhcpPool(gateway, prefix);
  const startInput = row.querySelector(".dhcp-start");
  const endInput = row.querySelector(".dhcp-end");
  const previousStart = row.dataset.derivedStart || "";
  const previousEnd = row.dataset.derivedEnd || "";
  if (pool) {
    if (force || !startInput.value.trim() || startInput.value.trim() === previousStart) startInput.value = pool.start;
    if (force || !endInput.value.trim() || endInput.value.trim() === previousEnd) endInput.value = pool.end;
    row.dataset.derivedStart = pool.start;
    row.dataset.derivedEnd = pool.end;
    row.querySelector(".dhcp-derived-note").textContent = `Gateway subnet ${pool.subnet} suggests ${pool.start} through ${pool.end}.`;
  } else {
    row.dataset.derivedStart = "";
    row.dataset.derivedEnd = "";
    row.querySelector(".dhcp-derived-note").textContent = "Enter a valid gateway IP and prefix to calculate a DHCP pool.";
  }
}

function updateNetworkGuide(current) {
  const network = current.isolatedNetworks[0];
  if (!network) return;
  const operatingMode = current.operatingMode === "router" ? "router" : "proxy";
  const routerMode = operatingMode === "router";
  const pair = examplePair(network, operatingMode);
  const real = subnetDetails(network.gatewayIp, network.prefix);
  const alias = routerMode ? null : cidrDetails(network.masqueradeCidr);
  const externalAddress = current.external.mode === "static" && current.external.ip
    ? `${current.external.ip}/${current.external.prefix}`
    : "DHCP address on eth0";
  const externalNextHop = current.external.mode === "static" && current.external.ip
    ? current.external.ip
    : "the reserved eth0 DHCP address";
  const realHost = pair?.realHost || "set a valid gateway";
  const aliasHost = pair?.aliasHost || (routerMode ? realHost : "set a valid alias CIDR");
  const realHostWithPrefix = pair ? `${pair.realHost}/${network.prefix}` : realHost;
  const gatewayWithPrefix = network.gatewayIp ? `${network.gatewayIp}/${network.prefix}` : "set gateway and prefix";
  const realCidr = real ? `${intToIpv4(real.network)}/${real.prefix}` : "set gateway and prefix";
  const aliasCidr = alias ? `${intToIpv4(alias.network)}/${alias.prefix}` : network.masqueradeCidr || "set alias CIDR";
  const routedCidr = routerMode ? realCidr : aliasCidr;

  $("#guide-real-host-concept").textContent = realHostWithPrefix;
  $("#guide-gateway-concept").textContent = network.gatewayIp || "gateway required";
  $("#guide-interface-concept").textContent = "eth1";
  $("#guide-third-title").textContent = routerMode ? "Direct routed subnet" : "Masquerade network";
  $("#guide-third-description").innerHTML = routerMode
    ? `<code id="guide-alias-concept">${esc(realCidr)}</code> is routed unchanged through the appliance. Production sees the VM's real address; no alias or address translation is used.`
    : `<code id="guide-alias-concept">${esc(aliasCidr)}</code> is a front-side alias range—not a second VM subnet. A route sends it to <code>eth0</code>, then the proxy maps each host number to the real subnet.`;
  $("#guide-client-purpose").innerHTML = routerMode
    ? `Connects directly to <span id="guide-client-alias">${esc(realHost)}</span>`
    : `Connects to alias <span id="guide-client-alias">${esc(aliasHost)}</span>`;
  $("#guide-route").textContent = `${routedCidr} via ${externalNextHop}`;
  $("#guide-external-address").textContent = externalAddress;
  $("#guide-translation-label").textContent = routerMode ? "DIRECT ROUTE" : "NETMAP";
  $("#guide-translation").textContent = routerMode ? `${realHost} · unchanged` : `${aliasHost} → ${realHost}`;
  $("#guide-isolated-interface").textContent = `eth1 · ${routerMode ? "downstream" : "isolated"} gateway`;
  $("#guide-isolated-gateway").textContent = gatewayWithPrefix;
  $("#guide-real-host").textContent = realHostWithPrefix;
  $("#guide-vm-gateway").textContent = network.gatewayIp || "gateway required";
  $("#guide-callout-title").textContent = routerMode ? "The address stays unchanged." : "The host number stays the same.";
  $("#guide-callout-text").innerHTML = routerMode
    ? `Production routes the real subnet <code>${esc(realCidr)}</code> through the appliance's <code>eth0</code> address. The VM remains <code>${esc(realHost)}</code> and uses <code>${esc(network.gatewayIp || "gateway required")}</code> as its gateway. There is no NETMAP or pinhole NAT.`
    : `Alias <code id="guide-callout-alias">${esc(aliasHost)}</code> reaches real VM <code id="guide-callout-real">${esc(realHost)}</code>. Do not assign the masquerade address to the VM. Add the route on the upstream router—or on one test client—to send the alias CIDR through the proxy's <code>eth0</code> address.`;
  $("#guide-packet-example").setAttribute("aria-label", routerMode
    ? `A production client routes the real subnet address ${realHost} through eth0 at ${externalAddress}. The appliance forwards it unchanged behind eth1, whose gateway is ${network.gatewayIp || "not set"}.`
    : `A production client routes ${aliasHost} through proxy eth0 at ${externalAddress}. The proxy maps it to ${realHost} behind eth1, whose gateway is ${network.gatewayIp || "not set"}.`);
  $("#topology-mode-label").textContent = routerMode ? "direct" : "NETMAP";
  $("#guide-rule").textContent = routerMode ? "Private at Layer 2 · reachable by routed policy" : "Never connect an isolated switch to production";
  $("#guide-multiple-description").textContent = routerMode
    ? "Each added row creates one more appliance NIC, one more private switch, and one real routed subnet. VMs from different rows do not share a switch."
    : "Each added row creates one more proxy NIC, one more private switch, one real subnet, and one unique alias subnet. VMs from different rows do not share a switch.";

  $("#guide-branch-source").textContent = current.external.mode === "static" && current.external.ip ? externalAddress : "One production connection · eth0 DHCP";
  $("#guide-branch-lines").style.setProperty("--branch-count", String(current.isolatedNetworks.length));
  $("#guide-branch-lines").innerHTML = current.isolatedNetworks.map(() => "<span></span>").join("");
  $("#guide-branch-targets").innerHTML = current.isolatedNetworks.map((item, index) => `
    <article><span>eth${index + 1} · ${esc(item.name || `private switch ${index + 1}`)}</span><strong>Gateway ${esc(item.gatewayIp || "required")}/${esc(item.prefix || "?")}</strong><small>${routerMode ? `Direct ${esc(subnetDetails(item.gatewayIp, item.prefix) ? `${intToIpv4(subnetDetails(item.gatewayIp, item.prefix).network)}/${item.prefix}` : "subnet required")}` : `Alias ${esc(item.masqueradeCidr || "required")}`}</small></article>`).join("");
  $("#guide-branch-diagram").setAttribute("aria-label", `Appliance eth0 branches to ${current.isolatedNetworks.length} separate downstream network${current.isolatedNetworks.length === 1 ? "" : "s"} in ${operatingMode} mode.`);
}

function updateModeUi(current) {
  const routerMode = current.operatingMode === "router";
  $("#mode-badge").textContent = routerMode ? "Router mode" : "Proxy mode";
  $("#mode-explanation").innerHTML = routerMode
    ? "<strong>Router mode:</strong> forwards real downstream CIDRs without NETMAP or access-IP pinholes. Add upstream routes through the appliance's stable eth0 address, optionally add routes beyond transit peers, and choose open or restricted forwarding. Selective Internet masquerade is available without NATing preserved management destinations."
    : "<strong>Proxy mode:</strong> preserves isolation behind translated alias CIDRs. Production routes each masquerade CIDR through eth0; NETMAP converts it to the real subnet. Optional whole-IP pinholes remain available.";
  document.querySelectorAll(".masquerade-field").forEach((element) => element.classList.toggle("hidden", routerMode));
  $("#pinholes-section").classList.toggle("hidden", routerMode);
  $("#router-routes-section").classList.toggle("hidden", !routerMode);
  $("#router-firewall-section").classList.toggle("hidden", !routerMode);
  $("#downstream-networks-title").textContent = routerMode ? "Downstream routed networks" : "Isolated networks";
  $("#downstream-networks-description").innerHTML = routerMode
    ? "NIC order matters: the first row maps to <code>eth1</code>, the second to <code>eth2</code>, and so on. Each VM uses the appliance gateway shown in its row; production reaches the real subnet through an upstream route."
    : "NIC order matters: the first row maps to <code>eth1</code>, the second to <code>eth2</code>, and so on. Attach every row to its own private hypervisor switch.";
  $("#route-hint").textContent = routerMode
    ? "Add each real downstream CIDR to the upstream router through the appliance's eth0 address. A static or reserved eth0 address is strongly recommended."
    : "Masquerade networks need a route through the appliance. Static pinhole IPs on the eth0 subnet do not.";
  $("#deployment-route-step").textContent = routerMode
    ? "Add the displayed real-subnet routes to clients or the upstream router, verify return routing, and then apply production firewall policy."
    : "Add the displayed masquerade routes to clients or an upstream router, then test before exposing access IPs broadly.";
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

function downstreamOptions(selected) {
  return profile.isolatedNetworks.map((network, networkIndex) =>
    `<option value="${esc(network.id)}" ${network.id === selected ? "selected" : ""}>eth${networkIndex + 1} · ${esc(network.name)}</option>`
  ).join("");
}

function staticRouteTemplate(item, index) {
  return `
    <article class="subcard static-route-row">
      <div class="subcard-header">
        <div class="subcard-title"><span class="interface-tag">ROUTE</span><strong>${esc(item.name || `Static route ${index + 1}`)}</strong></div>
        <button class="button danger remove-static-route" type="button">Remove</button>
      </div>
      <div class="field-grid four">
        <label>Label<input class="static-route-name" value="${esc(item.name || "")}" autocomplete="off"></label>
        <label>Transit interface<select class="static-route-network">${downstreamOptions(item.networkId)}</select></label>
        <label>Destination CIDR<input class="static-route-destination" value="${esc(item.destinationCidr || "")}" placeholder="10.90.99.0/24"></label>
        <label>Next-hop gateway<input class="static-route-gateway" value="${esc(item.gatewayIp || "")}" placeholder="10.80.0.1"></label>
        <label>Metric<span class="field-help">Lower is preferred.</span><input class="static-route-metric" type="number" min="1" max="32767" value="${esc(item.metric ?? 100)}"></label>
      </div>
    </article>`;
}

function firewallRuleTemplate(item, index) {
  const action = item.action || "allow";
  const direction = item.direction || "external-to-downstream";
  const protocol = item.protocol || "tcp";
  return `
    <article class="subcard firewall-rule-row">
      <div class="subcard-header">
        <div class="subcard-title"><span class="interface-tag">${action === "drop" ? "DROP" : "ALLOW"}</span><strong>${esc(item.name || `Firewall rule ${index + 1}`)}</strong></div>
        <button class="button danger remove-firewall-rule" type="button">Remove</button>
      </div>
      <div class="field-grid four">
        <label>Label<input class="firewall-rule-name" value="${esc(item.name || "")}" autocomplete="off"></label>
        <label>Action<select class="firewall-rule-action"><option value="allow" ${action === "allow" ? "selected" : ""}>Allow</option><option value="drop" ${action === "drop" ? "selected" : ""}>Drop</option></select></label>
        <label>Direction<select class="firewall-rule-direction"><option value="external-to-downstream" ${direction === "external-to-downstream" ? "selected" : ""}>External → downstream</option><option value="downstream-to-external" ${direction === "downstream-to-external" ? "selected" : ""}>Downstream → external</option></select></label>
        <label>Protocol<select class="firewall-rule-protocol"><option value="tcp" ${protocol === "tcp" ? "selected" : ""}>TCP</option><option value="udp" ${protocol === "udp" ? "selected" : ""}>UDP</option><option value="icmp" ${protocol === "icmp" ? "selected" : ""}>ICMP</option><option value="any" ${protocol === "any" ? "selected" : ""}>Any IP protocol</option></select></label>
        <label>Source CIDR<span class="field-help">Use /32 for one host.</span><input class="firewall-rule-source" value="${esc(item.sourceCidr || "")}" placeholder="192.168.2.3/32"></label>
        <label>Destination CIDR<span class="field-help">Use /32 for one host.</span><input class="firewall-rule-destination" value="${esc(item.destinationCidr || "")}" placeholder="10.90.99.11/32"></label>
        <label>Destination ports <span class="optional">TCP/UDP, comma-separated</span><input class="firewall-rule-ports" value="${esc((item.destinationPorts || []).join(", "))}" placeholder="22 or 514, 2055"></label>
      </div>
    </article>`;
}

function readStaticRouteRows() {
  return [...document.querySelectorAll(".static-route-row")].map((row, index) => ({
    name: row.querySelector(".static-route-name").value.trim() || `Static route ${index + 1}`,
    networkId: row.querySelector(".static-route-network").value,
    destinationCidr: row.querySelector(".static-route-destination").value.trim(),
    gatewayIp: row.querySelector(".static-route-gateway").value.trim(),
    metric: Number(row.querySelector(".static-route-metric").value),
  }));
}

function readFirewallRuleRows() {
  return [...document.querySelectorAll(".firewall-rule-row")].map((row, index) => ({
    name: row.querySelector(".firewall-rule-name").value.trim() || `Allow rule ${index + 1}`,
    action: row.querySelector(".firewall-rule-action").value,
    direction: row.querySelector(".firewall-rule-direction").value,
    protocol: row.querySelector(".firewall-rule-protocol").value,
    sourceCidr: row.querySelector(".firewall-rule-source").value.trim(),
    destinationCidr: row.querySelector(".firewall-rule-destination").value.trim(),
    destinationPorts: csv(row.querySelector(".firewall-rule-ports").value),
  }));
}

function readRouterPolicy() {
  return {
    staticRoutes: readStaticRouteRows(),
    firewall: {
      forwardPolicy: document.querySelector('input[name="forward-policy"]:checked')?.value || "open",
      rules: readFirewallRuleRows(),
      egressMasquerade: {
        enabled: $("#egress-masquerade-enabled").checked,
        sourceCidrs: csv($("#egress-source-cidrs").value),
        preserveDestinationCidrs: csv($("#egress-preserve-cidrs").value),
      },
    },
  };
}

function render(nextProfile, {resetDormantPinholes = false} = {}) {
  profile = structuredClone(nextProfile);
  profile.operatingMode = profile.operatingMode === "router" ? "router" : "proxy";
  if (profile.operatingMode === "proxy") {
    dormantProxyPinholes = structuredClone(profile.pinholes || []);
  } else if (resetDormantPinholes) {
    dormantProxyPinholes = [];
  }
  if (profile.operatingMode === "router") {
    dormantRouterPolicy = {
      staticRoutes: structuredClone(profile.staticRoutes || []),
      firewall: structuredClone(profile.firewall || {forwardPolicy: "open", rules: [], egressMasquerade: {enabled: false, sourceCidrs: [], preserveDestinationCidrs: []}}),
    };
  } else if (resetDormantPinholes) {
    dormantRouterPolicy = {staticRoutes: [], firewall: {forwardPolicy: "open", rules: [], egressMasquerade: {enabled: false, sourceCidrs: [], preserveDestinationCidrs: []}}};
  }
  document.querySelector(`input[name="operating-mode"][value="${profile.operatingMode}"]`).checked = true;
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
  const routerPolicy = profile.operatingMode === "router" ? profile : dormantRouterPolicy;
  const routerFirewall = routerPolicy.firewall || {forwardPolicy: "open", rules: [], egressMasquerade: {enabled: false, sourceCidrs: [], preserveDestinationCidrs: []}};
  $("#static-routes").innerHTML = (routerPolicy.staticRoutes || []).map(staticRouteTemplate).join("");
  $("#empty-static-routes").classList.toggle("hidden", Boolean(routerPolicy.staticRoutes?.length));
  $("#firewall-rules").innerHTML = (routerFirewall.rules || []).map(firewallRuleTemplate).join("");
  $("#empty-firewall-rules").classList.toggle("hidden", Boolean(routerFirewall.rules?.length));
  const forwardPolicy = routerFirewall.forwardPolicy === "restricted" ? "restricted" : "open";
  document.querySelector(`input[name="forward-policy"][value="${forwardPolicy}"]`).checked = true;
  const egress = routerFirewall.egressMasquerade || {};
  $("#egress-masquerade-enabled").checked = Boolean(egress.enabled);
  $("#egress-source-cidrs").value = (egress.sourceCidrs || []).join(", ");
  $("#egress-preserve-cidrs").value = (egress.preserveDestinationCidrs || []).join(", ");
  $("#egress-masquerade-fields").classList.toggle("hidden", !egress.enabled);
  updateModeUi(profile);
  refreshSummary();
  if (capabilities) renderDeploymentFields();
  scheduleValidation();
}

function readPinholeRows() {
  return [...document.querySelectorAll(".pinhole-row")].map((row, index) => ({
    name: row.querySelector(".pinhole-name").value.trim() || `Pinhole ${index + 1}`,
    networkId: row.querySelector(".pinhole-network").value,
    isolatedIp: row.querySelector(".pinhole-isolated").value.trim(),
    accessIp: row.querySelector(".pinhole-access").value.trim(),
  }));
}

function readProfile() {
  const operatingMode = document.querySelector('input[name="operating-mode"]:checked')?.value || "proxy";
  const current = {
    profileVersion: 1,
    operatingMode,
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
    pinholes: operatingMode === "router" ? [] : readPinholeRows(),
    staticRoutes: operatingMode === "router" ? readStaticRouteRows() : [],
    firewall: operatingMode === "router" ? readRouterPolicy().firewall : {
      forwardPolicy: "open",
      rules: [],
      egressMasquerade: {enabled: false, sourceCidrs: [], preserveDestinationCidrs: []},
    },
  };
  profile = current;
  return current;
}

function refreshSummary() {
  const current = readProfile();
  $("#summary-mode").textContent = current.operatingMode === "router" ? "Router · direct" : "Proxy · NETMAP";
  $("#summary-external").textContent = current.external.mode === "dhcp" ? "DHCP on eth0" : `${current.external.ip || "unset"}/${current.external.prefix}`;
  $("#summary-networks").textContent = String(current.isolatedNetworks.length);
  $("#summary-policy-label").textContent = current.operatingMode === "router" ? "Routes / allows" : "Pinholes";
  $("#summary-pinholes").textContent = current.operatingMode === "router" ? `${current.staticRoutes.length} / ${current.firewall.rules.length}` : String(current.pinholes.length);
  updateNetworkGuide(current);
}

function showMessages(selector, messages) {
  const box = $(selector);
  box.classList.toggle("hidden", !messages?.length);
  box.innerHTML = messages?.length ? `<ul>${messages.map((message) => `<li>${esc(message)}</li>`).join("")}</ul>` : "";
}

function routeMarkup(routes) {
  if (!routes.length) return '<div class="empty-state">No client routes generated.</div>';
  return routes.map((route) => `
    <div class="route">
      <div><strong>${esc(route.network)}</strong><small> · ${esc(route.destination)}</small><code>${esc(route.windows)}</code><code>${esc(route.linux)}</code></div>
      <button class="button ghost copy-route" data-command="${esc(route.windows)}" type="button">Copy Windows</button>
    </div>`).join("");
}

async function validate({quiet = false, epoch = null} = {}) {
  const requestEpoch = epoch ?? ++validationEpoch;
  const badge = $("#validation-badge");
  badge.className = "badge checking";
  badge.textContent = "Checking…";
  refreshSummary();
  try {
    const response = await fetch("/api/validate", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(profile)});
    const result = await response.json();
    if (requestEpoch !== validationEpoch) return false;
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
    if (requestEpoch !== validationEpoch) return false;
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
  const epoch = ++validationEpoch;
  validationTimer = setTimeout(() => validate({quiet: true, epoch}), 450);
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
  if (event.target.matches('input[name="operating-mode"]')) {
    if (event.target.value === "router") {
      dormantProxyPinholes = readPinholeRows();
    } else {
      dormantRouterPolicy = structuredClone(readRouterPolicy());
    }
    const current = readProfile();
    if (event.target.value === "proxy") {
      current.pinholes = structuredClone(dormantProxyPinholes);
    } else {
      current.staticRoutes = structuredClone(dormantRouterPolicy.staticRoutes);
      current.firewall = structuredClone(dormantRouterPolicy.firewall);
    }
    render(current);
    notify(current.operatingMode === "router"
      ? "Router mode selected. NETMAP aliases and pinholes are dormant while direct routing is active."
      : "Proxy mode selected. Its saved alias and pinhole controls are active again.");
    return;
  }
  if (event.target.matches('input[name="external-mode"]')) {
    $("#external-static").classList.toggle("hidden", event.target.value !== "static");
  }
  if (event.target.matches(".dhcp-enabled")) {
    const row = event.target.closest(".network-row");
    row.querySelector(".dhcp-fields").classList.toggle("hidden", !event.target.checked);
    if (event.target.checked) syncDhcpPool(row, {force: true});
  }
  if (event.target.matches("#egress-masquerade-enabled")) {
    $("#egress-masquerade-fields").classList.toggle("hidden", !event.target.checked);
  }
  if (event.target.matches(".network-gateway, .network-prefix")) {
    const row = event.target.closest(".network-row");
    syncDhcpPool(row, {force: true});
  }
  if (event.target.matches(".network-name, .pinhole-name, .static-route-name, .firewall-rule-name")) {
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
  const subnetOctet = index * 10;
  current.isolatedNetworks.push({
    id: uniqueId(), name: `Isolated network ${index}`, gatewayIp: `172.20.${subnetOctet}.1`, prefix: 24,
    masqueradeCidr: `172.31.${subnetOctet}.0/24`,
    dhcp: {enabled: false, start: `172.20.${subnetOctet}.100`, end: `172.20.${subnetOctet}.199`, dnsServers: []},
  });
  render(current);
});

$("#networks").addEventListener("click", (event) => {
  const deriveButton = event.target.closest(".derive-dhcp");
  if (deriveButton) {
    syncDhcpPool(deriveButton.closest(".network-row"), {force: true});
    refreshSummary();
    scheduleValidation();
    notify("DHCP pool recalculated from this network's gateway and prefix.");
    return;
  }
  const button = event.target.closest(".remove-network");
  if (!button) return;
  const current = readProfile();
  const id = button.closest(".network-row").dataset.id;
  current.isolatedNetworks = current.isolatedNetworks.filter((item) => item.id !== id);
  current.pinholes = current.pinholes.filter((item) => item.networkId !== id);
  current.staticRoutes = current.staticRoutes.filter((item) => item.networkId !== id);
  dormantProxyPinholes = dormantProxyPinholes.filter((item) => item.networkId !== id);
  dormantRouterPolicy.staticRoutes = dormantRouterPolicy.staticRoutes.filter((item) => item.networkId !== id);
  render(current);
});

$("#add-pinhole").addEventListener("click", () => {
  const current = readProfile();
  if (current.operatingMode === "router") return notify("Pinholes are disabled in Router mode because addresses are routed directly.");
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

$("#add-static-route").addEventListener("click", () => {
  const current = readProfile();
  if (!current.isolatedNetworks.length) return notify("Add a downstream transit interface first.");
  current.staticRoutes.push({name: `Static route ${current.staticRoutes.length + 1}`, networkId: current.isolatedNetworks[0].id, destinationCidr: "", gatewayIp: "", metric: 100});
  render(current);
});

$("#static-routes").addEventListener("click", (event) => {
  const button = event.target.closest(".remove-static-route");
  if (!button) return;
  const current = readProfile();
  const index = [...document.querySelectorAll(".static-route-row")].indexOf(button.closest(".static-route-row"));
  current.staticRoutes.splice(index, 1);
  render(current);
});

$("#add-firewall-rule").addEventListener("click", () => {
  const current = readProfile();
  current.firewall.forwardPolicy = "restricted";
  current.firewall.rules.push({name: `Allow rule ${current.firewall.rules.length + 1}`, action: "allow", direction: "external-to-downstream", protocol: "tcp", sourceCidr: "", destinationCidr: "", destinationPorts: []});
  render(current);
});

$("#firewall-rules").addEventListener("click", (event) => {
  const button = event.target.closest(".remove-firewall-rule");
  if (!button) return;
  const current = readProfile();
  const index = [...document.querySelectorAll(".firewall-rule-row")].indexOf(button.closest(".firewall-rule-row"));
  current.firewall.rules.splice(index, 1);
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
      render(JSON.parse(await file.text()), {resetDormantPinholes: true});
      notify("Profile imported. Validate before export.");
    } else {
      const response = await fetch("/api/import", {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: await file.arrayBuffer()});
      const result = await response.json();
      if (!response.ok) throw result;
      render(result.profile, {resetDormantPinholes: true});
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
    const routeDetail = profile.operatingMode === "router"
      ? `${network.gatewayIp}/${network.prefix} · direct routed subnet`
      : `${network.gatewayIp}/${network.prefix} · alias ${network.masqueradeCidr}`;
    rows.push(`<div class="network-map-row"><span class="mapping-role"><strong>eth${index + 1}</strong><br>${profile.operatingMode === "router" ? "Downstream" : "Isolated"}</span><label>Private hypervisor switch${input}</label><label>${profile.operatingMode === "router" ? "Gateway and route" : "Gateway and alias"}<input value="${esc(routeDetail)}" disabled></label></div>`);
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
  .then((result) => render(result.profile, {resetDormantPinholes: true}))
  .catch(() => showMessages("#errors", ["Could not load the default profile. Restart the configurator."]));
loadCapabilities();
