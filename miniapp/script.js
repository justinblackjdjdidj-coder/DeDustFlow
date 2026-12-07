
/*
 DUSTFLOW — frontend controller
 Uses Telegram WebApp initData and the Python API.
*/

/* An empty DUSTFLOW_API_BASE means "same origin", which is how the Mini App is
   served (/app) by the API itself. Only fall back to localhost when the page is
   opened straight from disk. */
const API_BASE = (
  window.DUSTFLOW_API_BASE ||
  (location.protocol === "file:" ? "http://127.0.0.1:8000" : "")
).replace(/\/$/, "");
const tg = window.Telegram?.WebApp;

const state = {
    user: null,
    mining: null,
    busy: false,
    sessionReady: false,
    market: null,
    wallet: null
};

const $ = (id) => document.getElementById(id);

if (tg) {
    tg.ready();
    tg.expand();
}



 // ----------------------------------
// API REQUESTS
// ----------------------------------

async function authenticateTelegram() {
    if (!tg || !tg.initData) {
        throw new Error(
            "Open DustFlow inside Telegram to connect your account."
        );
    }

    if (state.sessionReady) {
        return true;
    }

    const response = await fetch(
        `${API_BASE}/api/session`,
        {
            method: "POST",
            headers: {
                "X-Telegram-Init-Data": tg.initData
            }
        }
    );

    if (!response.ok) {
        let errorMessage = "Telegram authentication failed.";

        try {
            const errorData = await response.json();
            errorMessage = errorData.detail || errorMessage;
        } catch {}

        throw new Error(errorMessage);
    }

    state.sessionReady = true;
    return true;
}


async function apiRequest(
    path,
    method = "GET",
    body = null
) {
    await authenticateTelegram();

    const response = await fetch(
        `${API_BASE}${path}`,
        {
            method,
            headers: {
                "Content-Type": "application/json",
                "X-Telegram-Init-Data": tg.initData
            },
            body: body !== null
                ? JSON.stringify(body)
                : undefined
        }
    );

    let result = {};

    try {
        result = await response.json();
    } catch {}

    if (!response.ok) {
        const detail = result.detail;

        if (detail && typeof detail === "object") {
            const error = new Error(detail.message || detail.code || "Request failed.");
            error.code = detail.code;
            throw error;
        }

        throw new Error(detail || "Request failed.");
    }

    return result;
}


// ----------------------------------
// TON CONNECT
// ----------------------------------
const TON_CONNECT_MANIFEST_URL =
    "https://delicate-brook-0413.klinsmanokojie.workers.dev/tonconnect-manifest.json";

let tonConnectUI = null;
let walletWasConnected = false;


function shortenAddress(address) {
    if (!address) {
        return "";
    }

    return (
        address.slice(0, 6) +
        "..." +
        address.slice(-6)
    );
}


function manifestIsConfigured() {
    try {
        const url = new URL(
            TON_CONNECT_MANIFEST_URL
        );

        return (
            url.protocol === "https:" &&
            !url.hostname.includes("YOUR_PUBLIC_DOMAIN")
        );

    } catch {
        return false;
    }
}


async function saveConnectedWallet(wallet) {
    if (!wallet || !wallet.account) {
        return;
    }

    const address = wallet.account.address;

    state.wallet = wallet;
    walletWasConnected = true;

    showMessage(
        "wallet-status",
        "Wallet connected"
    );

    const button = $("connect-wallet");

    if (button) {
        button.textContent = "Disconnect wallet";
    }

    showMessage(
        "wallet-message",
        `Connected: ${shortenAddress(address)}`
    );

    try {
        await apiRequest(
            "/api/wallet/connect",
            "POST",
            {
                wallet_address: address
            }
        );

        showMessage(
            "wallet-message",
            `Wallet saved: ${shortenAddress(address)}`
        );

    } catch (error) {
        showMessage(
            "wallet-message",
            `Wallet connected, but saving failed: ${error.message}`
        );
    }
}


async function handleWalletDisconnected() {
    state.wallet = null;

    showMessage(
        "wallet-status",
        "Wallet not connected"
    );

    const button = $("connect-wallet");

    if (button) {
        button.textContent = "Connect TON Wallet";
    }

    showMessage(
        "wallet-message",
        "Wallet disconnected."
    );

    // Do not call the API on the initial
    // disconnected state during page loading.
    if (!walletWasConnected) {
        return;
    }

    walletWasConnected = false;

    try {
        await apiRequest(
            "/api/wallet/disconnect",
            "POST"
        );

    } catch (error) {
        showMessage(
            "wallet-message",
            `Wallet disconnected locally. API update failed: ${error.message}`
        );
    }
}


function initializeTonConnect() {
    if (!window.TON_CONNECT_UI) {
        showMessage(
            "wallet-message",
            "TON Connect library failed to load. Check your internet connection."
        );

        return;
    }

    if (!manifestIsConfigured()) {
        showMessage(
            "wallet-message",
            "TON Connect needs your public HTTPS manifest URL."
        );

        return;
    }

    try {
        tonConnectUI =
            new window.TON_CONNECT_UI.TonConnectUI({
                manifestUrl:
                    TON_CONNECT_MANIFEST_URL
            });

        tonConnectUI.onStatusChange(
            async wallet => {
                if (wallet) {
                    await saveConnectedWallet(wallet);
                } else {
                    await handleWalletDisconnected();
                }
            }
        );

    } catch (error) {
        showMessage(
            "wallet-message",
            `TON Connect initialization failed: ${error.message}`
        );
    }
}

// ----------------------------------
// DISPLAY HELPERS
// ----------------------------------

function formatDUST(value) {
    const number = Number(value);

    if (!Number.isFinite(number)) {
        return "0.0000";
    }

    return number.toLocaleString(
        "en-US",
        {
            minimumFractionDigits: 4,
            maximumFractionDigits: 4
        }
    );
}


function formatNumber(value, decimals = 2) {
    const number = Number(value);

    if (!Number.isFinite(number)) {
        return "—";
    }

    return number.toLocaleString(
        "en-US",
        {
            minimumFractionDigits: 0,
            maximumFractionDigits: decimals
        }
    );
}


function showMessage(id, message) {
    const element = $(id);

    if (element) {
        element.textContent = String(message ?? "");
    }
}


// Preserves the small status icon in the HTML.
function showStatus(id, message) {
    const element = $(id);

    if (!element) {
        return;
    }

    const icon = element.querySelector("i");

    if (icon) {
        element.replaceChildren(
            icon,
            document.createTextNode(` ${message}`)
        );
    } else {
        element.textContent = message;
    }
}


function setBusy(value) {
    state.busy = value;

    const button = $("mining-button");

    if (!button) {
        return;
    }

    button.disabled = value;

    button.textContent = value
        ? "Please wait..."
        : state.mining?.active
            ? "Claim mining"
            : "Start mining";
}


// ----------------------------------
// USER ACCOUNT
// ----------------------------------

function renderUser(user) {
    state.user = user;

    const level = Number(user.level || 1);
    const rate = Number(user.mining_rate || 0);
    const multiplier = rate / 5;

    showMessage(
        "balance",
        formatDUST(user.balance)
    );

    showMessage("header-level", level);
    showMessage("current-level", level);
    showMessage("vault-level", level);

    showMessage(
        "mining-rate",
        `${formatNumber(rate)} DUST/hour`
    );

    showMessage(
        "referral-count",
        user.referral_count || 0
    );

    showMessage(
        "multiplier",
        `×${multiplier.toFixed(2)}`
    );

    showMessage(
        "hourly-rate",
        formatNumber(rate)
    );

    showMessage(
        "daily-rate",
        formatDUST(rate * 24).replace(/\.0000$/, "")
    );

    showMessage(
        "boost-rate",
        `×${multiplier.toFixed(2)}`
    );

    renderUpgrade(level);
}


// ----------------------------------
// VAULT LEVELS
// ----------------------------------

function getNextLevel(level) {
    const milestones = [
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10,
        15, 20, 25, 30,
        40, 50, 60, 70, 80, 90,
        100, 110, 120, 130, 140,
        150, 160, 170, 180, 190, 200
    ];

    return milestones.find(
        value => value > level
    ) || null;
}


function renderUpgrade(level) {
    const next = getNextLevel(level);
    const upgradeButton = $("upgrade-button");

    if (!next) {
        showMessage("next-level", "MAX");
        showMessage("upgrade-price", "—");

        if (upgradeButton) {
            upgradeButton.disabled = true;
            upgradeButton.textContent = "Maximum level";
        }

        return;
    }

    showMessage("next-level", next);

    const price =
        level === 1 && next === 2
            ? 2
            : next - level;

    showMessage(
        "upgrade-price",
        `${price} TON`
    );

    if (upgradeButton) {
        upgradeButton.disabled = false;
        upgradeButton.textContent = "Upgrade";
    }
}


// ----------------------------------
// MINING DISPLAY
// ----------------------------------

function renderMining(mining) {
    state.mining = mining;

    const button = $("mining-button");

    if (!mining.active) {
        showStatus("mining-status", "Inactive");

        // HTML already displays DUST beside this number.
        showMessage("mined-amount", "0.0000");

        showMessage(
            "cycle-time",
            "0 / 24 hours"
        );

        const progress = $("mining-progress");

        if (progress) {
            progress.style.width = "0%";
        }

        if (button) {
            button.textContent = "Start mining";
            button.disabled = false;
        }

        return;
    }

    const elapsed = Math.max(
        0,
        Number(mining.elapsed_hours || 0)
    );

    const mined = Math.max(
        0,
        Number(mining.mined || 0)
    );

    const progressValue = Math.min(
        (elapsed / 24) * 100,
        100
    );

    showStatus(
        "mining-status",
        mining.completed
            ? "Cycle complete"
            : "Running"
    );

    // Keep the amount separate from the DUST label in index.html.
    showMessage(
        "mined-amount",
        formatDUST(mined)
    );

    showMessage(
        "cycle-time",
        `${elapsed.toFixed(2)} / 24 hours`
    );

    const progress = $("mining-progress");

    if (progress) {
        progress.style.width = `${progressValue}%`;
    }

    if (button) {
        button.textContent =
            mined > 0
                ? "Claim mining"
                : "Mining active";

        button.disabled = mined <= 0;
    }
}


// ----------------------------------
// DUST MARKET
// ----------------------------------

async function loadDustMarket() {
    try {
        const response = await fetch(
            `${API_BASE}/api/market/dust-ton`
        );

        let market = {};

        try {
            market = await response.json();
        } catch {}

        if (!response.ok) {
            throw new Error(
                market.detail ||
                "Market data is unavailable."
            );
        }

        state.market = market;
        renderDustMarket(market);

    } catch (error) {
        showMessage(
            "market-price",
            "Unavailable"
        );

        showMessage(
            "market-change",
            "Market data unavailable"
        );

        showMessage(
            "market-source",
            "Unable to load DUST market data."
        );

        showMessage(
            "swap-message",
            "Live market data could not be loaded. Swapping is not enabled."
        );
    }
}


function renderDustMarket(market) {
    const price = Number(
        market.price_ton_per_dust
    );

    if (Number.isFinite(price) && price > 0) {
        showMessage(
            "market-price",
            `${formatNumber(price, 9)} TON`
        );
    } else {
        showMessage(
            "market-price",
            "Unavailable"
        );
    }

    const change = Number(
        market.price_change_24h_percent
    );

    if (Number.isFinite(change)) {
        const sign = change > 0 ? "+" : "";

        showMessage(
            "market-change",
            `${sign}${change.toFixed(2)}% (24h)`
        );
    } else {
        showMessage(
            "market-change",
            "24h change unavailable"
        );
    }

    showMessage(
        "market-liquidity",
        `$${formatNumber(market.liquidity_usd)}`
    );

    showMessage(
        "market-volume",
        `$${formatNumber(market.volume_24h_usd)}`
    );

    showMessage(
        "market-source",
        `Source: ${market.data_source || "Market provider"}`
    );

    showMessage(
        "swap-message",
        "Market data is read-only. Swap transactions are not enabled."
    );
}


// ----------------------------------
// LOAD ACCOUNT
// ----------------------------------

async function loadAccount() {
    try {
        showMessage(
            "connection-message",
            "Connecting to DustFlow..."
        );

        const user = await apiRequest("/api/me");

        renderUser(user);

        const mining = await apiRequest(
            "/api/mining/status"
        );

        renderMining(mining);

        showMessage(
            "connection-message",
            "Connected to DustFlow"
        );

    } catch (error) {
        showMessage(
            "connection-message",
            error.message
        );

        showMessage(
            "mining-message",
            error.message
        );
    }
}


// ----------------------------------
// START / CLAIM MINING
// ----------------------------------

async function handleMiningButton() {
    if (state.busy) {
        return;
    }

    try {
        setBusy(true);

        if (!state.mining?.active) {
            const result = await apiRequest(
                "/api/mining/start",
                "POST"
            );

            showMessage(
                "mining-message",
                result.started
                    ? "Your mining cycle has started."
                    : result.message || "Mining could not be started."
            );

        } else {
            const result = await apiRequest(
                "/api/mining/claim",
                "POST"
            );

            showMessage(
                "mining-message",
                `Collected ${formatDUST(result.reward)} DUST.`
            );
        }

        await loadAccount();

    } catch (error) {
        showMessage(
            "mining-message",
            error.message
        );

    } finally {
        setBusy(false);

        if (state.mining) {
            renderMining(state.mining);
        }
    }
}


// ----------------------------------
// PAGE NAVIGATION
// ----------------------------------

function openPage(name) {
    const targetPage = $(`page-${name}`);

    if (!targetPage) {
        return;
    }

    document.querySelectorAll(".page").forEach(page => {
        page.classList.toggle(
            "active",
            page.id === `page-${name}`
        );
    });

    document.querySelectorAll(".nav-button").forEach(button => {
        button.classList.toggle(
            "active",
            button.dataset.page === name
        );
    });
}


document.querySelectorAll(
    ".nav-button, .action-card, .menu-link"
).forEach(button => {
    button.addEventListener("click", () => {
        const page = button.dataset.page;

        if (page) {
            openPage(page);
        }
    });
});


// ----------------------------------
// BUTTON EVENTS
// ----------------------------------

const miningButton = $("mining-button");

if (miningButton) {
    miningButton.addEventListener(
        "click",
        handleMiningButton
    );
}


const upgradeButton = $("upgrade-button");

if (upgradeButton) {
    upgradeButton.addEventListener("click", async () => {
        upgradeButton.disabled = true;
        try {
            const state = await loadPaymentState();
            if (state.payments_enabled) {
                await startLiveUpgrade();
                return;
            }

            const quote = await apiRequest("/api/vault/quote");
            if (!quote.success) {
                showMessage("upgrade-message", quote.message || "No upgrade available.");
                return;
            }
            showMessage(
                "upgrade-message",
                `Quote: Level ${quote.current_level} → ${quote.next_level}, ${quote.price_ton} TON. Payments are off in this build (${(state.blockers || [])[0] || "not configured"}).`
            );
        } catch (error) {
            showMessage("upgrade-message", error.message);
        } finally {
            upgradeButton.disabled = false;
        }
    });
}


const testPaymentButton = $("test-payment-button");
if (testPaymentButton) {
    testPaymentButton.addEventListener("click", async () => {
        testPaymentButton.disabled = true;
        try {
            const quote = await apiRequest("/api/vault/quote");
            if (!quote.success) {
                showMessage("payment-message", quote.message || "No upgrade is available.");
                return;
            }
            const result = await apiRequest("/api/payments/test-intent", "POST", {
                target_level: quote.next_level, asset: "TON"
            });
            showMessage("payment-message", `Test record ${result.intent.intent_id} created. No TON was sent or verified.`);
        } catch (error) {
            showMessage("payment-message", error.message);
        } finally {
            testPaymentButton.disabled = false;
        }
    });
}

const historyButton = $("history-button");
if (historyButton) {
    historyButton.addEventListener("click", async () => {
        historyButton.disabled = true;
        try {
            const result = await apiRequest("/api/transactions");
            const rows = result.transactions || [];
            const summary = rows.length
                ? rows.slice(0, 8).map(row => `${row.transaction_type}: ${formatDUST(row.amount)} DUST`).join(" | ")
                : "No ledger entries yet.";
            showMessage("history-message", summary);
        } catch (error) {
            showMessage("history-message", error.message);
        } finally {
            historyButton.disabled = false;
        }
    });
}

const inviteButton = $("invite-button");

if (inviteButton) {
    inviteButton.addEventListener("click", async () => {
        try {
            const referral = await apiRequest("/api/referrals");
            const link = referral.invite_link;
            showMessage("invite-message", `Your invite link: ${link}`);
            if (tg && tg.openTelegramLink) {
                // Use Telegram's share URL; user confirms the recipient.
                const share = `https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent("Join me on DustFlow")}`;
                tg.openTelegramLink(share);
            }
        } catch (error) {
            showMessage("invite-message", error.message);
        }
    });
}

const walletButton = $("connect-wallet");

if (walletButton) {
    walletButton.addEventListener(
        "click",
        async () => {
            if (!tonConnectUI) {
                showMessage(
                    "wallet-message",
                    "TON Connect is not configured yet. Set your public manifest URL first."
                );

                return;
            }

            try {
                if (tonConnectUI.connected) {
                    await tonConnectUI.disconnect();
                } else {
                    await tonConnectUI.openModal();
                }

            } catch (error) {
                showMessage(
                    "wallet-message",
                    `Wallet action failed: ${error.message}`
                );
            }
        }
    );
}


const withdrawButton = $("withdraw-button");

if (withdrawButton) {
    withdrawButton.addEventListener("click", async () => {
        const amount = Number($("withdraw-amount")?.value);
        if (!Number.isFinite(amount) || amount < 10000) {
            showMessage("withdraw-message", "Enter at least 10,000 DUST for a request record.");
            return;
        }
        withdrawButton.disabled = true;
        try {
            const result = await apiRequest("/api/withdrawals/request", "POST", { amount });
            showMessage("withdraw-message", `Request ${result.request.request_id} recorded (${result.request.status}). This is not a payout.`);
            await loadAccount();
        } catch (error) {
            showMessage("withdraw-message", error.message);
        } finally {
            withdrawButton.disabled = false;
        }
    });
}


const swapButton = $("swap-button");

if (swapButton) {
    swapButton.addEventListener("click", async () => {
        const amount = Number($("swap-amount")?.value);
        const asset = $("swap-asset")?.value || "TON";
        if (!Number.isFinite(amount) || amount <= 0) {
            showMessage("swap-message", "Enter a positive amount for a quote.");
            return;
        }
        swapButton.disabled = true;
        try {
            const state = await loadPaymentState();
            if ((state.swap_credit_enabled || state.swap_enabled) && asset === "TON") {
                await startLiveSwap(amount);
                return;
            }

            const quote = await apiRequest("/api/swap/quote", "POST", { asset_in: asset, amount });
            showMessage("swap-message", `Estimated output: ${formatNumber(quote.amount_out, 9)} ${quote.asset_out}. Price-based preview only; swaps are off in this build.`);
            showMessage("swap-output", formatNumber(quote.amount_out, 9));
        } catch (error) {
            showMessage("swap-message", error.message);
        } finally {
            swapButton.disabled = false;
        }
    });
}


// ----------------------------------
// LIVE TON PAYMENTS (server-gated)
// ----------------------------------
// The invoice always comes from the server: the amount, the treasury address and
// the unique comment are generated there and verified on-chain before anything is
// credited. The front end never invents a price, an address or a comment.
//
// If the operator has not enabled payments (or any config check fails) the server
// answers 409 and this falls back to the preview the page had before.

const PAYMENT_STATE = { value: null };

async function loadPaymentState(force = false) {
    if (PAYMENT_STATE.value && !force) {
        return PAYMENT_STATE.value;
    }

    try {
        PAYMENT_STATE.value = await apiRequest("/api/payments/network");
    } catch (error) {
        PAYMENT_STATE.value = {
            payments_enabled: false,
            swap_credit_enabled: false,
            network: "unknown",
            blockers: [error.message]
        };
    }

    return PAYMENT_STATE.value;
}

function shortReason(error) {
    const code = error && error.code ? `${error.code}: ` : "";
    return `${code}${(error && error.message) || "Payment is not available right now."}`;
}

async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        return false;
    }
}

function clearActions(id) {
    const old = document.getElementById(`${id}-actions`);
    if (old) {
        old.remove();
    }
}

function renderInvoice(id, invoice, checkPath, headline = "") {
    const box = $(id);
    const ton = formatNumber(Number(invoice.amount_ton), 9);
    const lines = [
        ...(headline ? [headline, ""] : []),
        `Send exactly ${ton} TON on ${invoice.network}.`,
        `Address: ${invoice.destination}`,
        `Comment: ${invoice.comment}`,
        "",
        "The comment is what links your transfer to this order. Send the exact amount from any wallet; the balance updates after the transfer is confirmed."
    ];

    if (box) {
        box.textContent = lines.join("\n");
        box.style.whiteSpace = "pre-wrap";
    }

    clearActions(id);

    const actions = document.createElement("div");
    actions.id = `${id}-actions`;
    actions.style.display = "flex";
    actions.style.gap = "8px";
    actions.style.flexWrap = "wrap";
    actions.style.marginTop = "8px";

    const copyAddress = document.createElement("button");
    copyAddress.type = "button";
    copyAddress.textContent = "Copy address";
    copyAddress.addEventListener("click", async () => {
        const ok = await copyText(invoice.destination);
        copyAddress.textContent = ok ? "Address copied" : "Copy failed";
    });

    const copyComment = document.createElement("button");
    copyComment.type = "button";
    copyComment.textContent = "Copy comment";
    copyComment.addEventListener("click", async () => {
        const ok = await copyText(invoice.comment);
        copyComment.textContent = ok ? "Comment copied" : "Copy failed";
    });

    const check = document.createElement("button");
    check.type = "button";
    check.textContent = "I've sent it";
    check.addEventListener("click", async () => {
        check.disabled = true;
        check.textContent = "Checking...";
        try {
            const result = await apiRequest(checkPath, "POST", {
                invoice_id: invoice.invoice_id
            });

            if (result.credited) {
                showMessage(id, "Payment verified and credited.");
                await loadAccount();
            } else {
                const reason = result.detail || result.reason || "not confirmed yet";
                showMessage(
                    id,
                    `Not credited yet: ${reason}. Give the network a moment and check again.`
                );
            }
        } catch (error) {
            showMessage(id, shortReason(error));
        } finally {
            check.disabled = false;
            check.textContent = "I've sent it";
        }
    });

    actions.append(copyAddress, copyComment, check);

    if (box && box.parentNode) {
        box.parentNode.insertBefore(actions, box.nextSibling);
    }
}

async function startLiveUpgrade() {
    const quote = await apiRequest("/api/vault/quote");

    if (!quote.success) {
        showMessage("upgrade-message", quote.message || "No upgrade available.");
        return;
    }

    const invoice = await apiRequest("/api/payments/upgrade/invoice", "POST", {
        target_level: quote.next_level
    });

    renderInvoice("upgrade-message", invoice, "/api/payments/upgrade/check");
}

async function startLiveSwap(amountTon) {
    const quote = await apiRequest("/api/payments/swap/quote", "POST", {
        amount_ton: amountTon
    });

    const created = await apiRequest("/api/payments/swap/invoice", "POST", {
        quote_id: quote.quote_id
    });

    renderInvoice(
        "swap-message",
        created.invoice,
        "/api/payments/swap/check",
        `${formatNumber(quote.amount_ton, 9)} TON converts to about ${formatNumber(quote.dust_out, 2)} DUST at ${formatNumber(quote.rate_ton_per_dust, 12)} TON per DUST.`
    );
}


// ----------------------------------
// CHANNEL GATE + INITIAL LOAD
// ----------------------------------
async function checkChannelOnOpen() {
    const gate = $("channel-gate");
    const joinLink = $("channel-join-link");
    const message = $("channel-gate-message");
    const checkButton = $("channel-check-button");

    if (!tg || !tg.initData) {
        if (gate) gate.hidden = false;
        if (message) message.textContent = "Open DustFlow from its Telegram bot to continue.";
        return;
    }

    if (checkButton) checkButton.disabled = true;
    if (message) message.textContent = "Checking channel membership...";

    try {
        const response = await fetch(`${API_BASE}/api/channel/status`, {
            headers: { "X-Telegram-Init-Data": tg.initData }
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(result.detail || "Membership check is temporarily unavailable.");
        }

        if (joinLink && result.join_url) joinLink.href = result.join_url;
        if (result.is_member) {
            if (gate) gate.hidden = true;
            await loadAccount();
            await loadDustMarket();
        } else {
            if (gate) gate.hidden = false;
            if (message) message.textContent = "Join the official channel, then return here and tap the check button.";
        }
    } catch (error) {
        if (gate) gate.hidden = false;
        if (message) message.textContent = error.message || "Could not verify membership. Please try again.";
    } finally {
        if (checkButton) checkButton.disabled = false;
    }
}

const channelCheckButton = $("channel-check-button");
if (channelCheckButton) {
    channelCheckButton.addEventListener("click", checkChannelOnOpen);
}
const channelJoinLink = $("channel-join-link");
if (channelJoinLink && tg && typeof tg.openTelegramLink === "function") {
    channelJoinLink.addEventListener("click", event => {
        event.preventDefault();
        tg.openTelegramLink(channelJoinLink.href);
    });
}

initializeTonConnect();
checkChannelOnOpen();

// Page navigation
function dustflowShowPage(page){
 document.querySelectorAll(".page").forEach(p=>p.classList.toggle("active",p.id==="page-"+page));
 document.querySelectorAll(".nav-button").forEach(b=>b.classList.toggle("active",b.dataset.page===page));
 if(page==="levels") renderLevelCatalogue();
}
document.addEventListener("click",event=>{
 const button=event.target.closest("[data-page]");
 if(button){event.preventDefault();dustflowShowPage(button.dataset.page);}
});

// Six-language interface. English is the fallback; Arabic uses RTL direction.
const DF_LANGS={
 en:{Mining:"Mining",Menu:"Menu",Friends:"Friends","Wallet & Payouts":"Wallet & Payouts","DUST Vault":"DUST Vault","Mining Levels":"Mining Levels","DUST BALANCE":"DUST BALANCE","Active Mining":"Active Mining","Join the DustFlow Channel":"Join the DustFlow Channel","I've joined — Check Again":"I've joined — Check Again"},
 es:{Mining:"Minería",Menu:"Menú",Friends:"Amigos","Wallet & Payouts":"Billetera y retiros","DUST Vault":"Bóveda DUST","Mining Levels":"Niveles de minería","DUST BALANCE":"SALDO DUST","Active Mining":"Minería activa","Join the DustFlow Channel":"Únete al canal DustFlow","I've joined — Check Again":"Ya me uní — Comprobar"},
 fr:{Mining:"Minage",Menu:"Menu",Friends:"Amis","Wallet & Payouts":"Portefeuille et retraits","DUST Vault":"Coffre DUST","Mining Levels":"Niveaux de minage","DUST BALANCE":"SOLDE DUST","Active Mining":"Minage actif","Join the DustFlow Channel":"Rejoindre le canal DustFlow","I've joined — Check Again":"J'ai rejoint — Vérifier"},
 ru:{Mining:"Майнинг",Menu:"Меню",Friends:"Друзья","Wallet & Payouts":"Кошелёк и вывод","DUST Vault":"Хранилище DUST","Mining Levels":"Уровни майнинга","DUST BALANCE":"БАЛАНС DUST","Active Mining":"Активный майнинг","Join the DustFlow Channel":"Подписаться на канал DustFlow","I've joined — Check Again":"Я подписался — Проверить"},
 pt:{Mining:"Mineração",Menu:"Menu",Friends:"Amigos","Wallet & Payouts":"Carteira e saques","DUST Vault":"Cofre DUST","Mining Levels":"Níveis de mineração","DUST BALANCE":"SALDO DUST","Active Mining":"Mineração ativa","Join the DustFlow Channel":"Entrar no canal DustFlow","I've joined — Check Again":"Já entrei — Verificar"},
 ar:{Mining:"التعدين",Menu:"القائمة",Friends:"الأصدقاء","Wallet & Payouts":"المحفظة والسحب","DUST Vault":"خزنة DUST","Mining Levels":"مستويات التعدين","DUST BALANCE":"رصيد DUST","Active Mining":"التعدين النشط","Join the DustFlow Channel":"انضم إلى قناة DustFlow","I've joined — Check Again":"انضممت — تحقق"}
};
function applyDustFlowLanguage(code){
 const dict=DF_LANGS[code]||DF_LANGS.en;
 document.documentElement.lang=code;document.documentElement.dir=code==="ar"?"rtl":"ltr";
 document.querySelectorAll(".page-title,.card-label,.active-mining .heading-text h2,#channel-gate-title,#channel-check-button,.nav-button small").forEach(el=>{
  const raw=el.dataset.originalText||(el.dataset.originalText=el.textContent.trim());
  if(dict[raw])el.textContent=dict[raw];
 });
 localStorage.setItem("dustflow-language",code);
}
const dfLanguageSelect=document.getElementById("language-select");
if(dfLanguageSelect){const saved=localStorage.getItem("dustflow-language")||"en";dfLanguageSelect.value=saved;applyDustFlowLanguage(saved);dfLanguageSelect.addEventListener("change",()=>applyDustFlowLanguage(dfLanguageSelect.value));}

// Level milestone catalogue
const DF_LEVELS=[1,2,3,4,5,6,7,8,9,10,15,20,25,30,40,50,60,70,80,90,100,110,120,130,140,150,160,170,180,190,200];
const DF_MULT={1:1,2:1.1,3:1.2,4:1.3,5:1.45,6:1.6,7:1.75,8:1.9,9:2.1,10:2.3,15:3,20:4,25:5,30:6.5,40:8,50:10,60:12,70:14,80:16,90:18,100:20,110:22,120:25,130:27.5,140:30,150:32.5,160:35,170:37.5,180:40,190:45,200:50};
function renderLevelCatalogue(){
 const host=document.getElementById("levels-list");if(!host)return;
 const level=Number(state.user?.level||1),rate=Number(state.user?.mining_rate||state.user?.rate||5);
 const filter=document.querySelector(".level-filter.active")?.dataset.levelFilter||"all";
 const current=document.getElementById("levels-current"),rateEl=document.getElementById("levels-rate"),daily=document.getElementById("levels-daily");
 if(current)current.textContent=level;if(rateEl)rateEl.textContent=`${formatNumber(rate)} DUST/h`;if(daily)daily.textContent=`${formatNumber(rate*24)} DUST`;
 host.innerHTML="";
 DF_LEVELS.filter(n=>filter==="all"||(filter==="early"&&n<=10)||(filter==="mid"&&n>=15&&n<=50)||(filter==="high"&&n>=60)).forEach(n=>{
  const m=DF_MULT[n]||1,item=document.createElement("div");item.className="level-item"+(n===level?" current":"");
  const status=n===level?"CURRENT":n<level?"UNLOCKED":"LOCKED";
  item.innerHTML=`<div class="level-number">${n}</div><div><h3>Level ${n}</h3><p>×${m.toFixed(2)} multiplier · ${formatNumber(5*m)} DUST/hour</p></div><div class="level-tag">${status}</div>`;
  host.appendChild(item);
 });
}
document.querySelectorAll("[data-level-filter]").forEach(b=>b.addEventListener("click",()=>{document.querySelectorAll("[data-level-filter]").forEach(x=>x.classList.toggle("active",x===b));renderLevelCatalogue();}));
const levelOpen=document.getElementById("open-levels");if(levelOpen)levelOpen.addEventListener("click",()=>dustflowShowPage("levels"));
