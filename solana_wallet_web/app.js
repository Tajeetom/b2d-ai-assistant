/**
 * Solana Wallet Monitor - Frontend Application
 * Handles wallet connection, balance monitoring, and UI interactions
 * Supports Phantom wallet integration
 */

// ============================================
// Configuration
// ============================================
const CONFIG = {
    RPC_URL: 'https://api.mainnet-beta.solana.com',
    LAMPORTS_PER_SOL: 1_000_000_000,
    SOL_PRICE_USD: 150.00,
    DEFAULT_POLL_INTERVAL: 10,
    MAX_POLL_INTERVAL: 60,
    MIN_POLL_INTERVAL: 5,
    PHANTOM_DETECT_TIMEOUT: 2000,
};

// ============================================
// State
// ============================================
const state = {
    walletAddress: '',
    isConnected: false,
    isMonitoring: false,
    balance: 0,
    lamports: 0,
    pollIntervalId: null,
    pollInterval: CONFIG.DEFAULT_POLL_INTERVAL,
    autoRefresh: true,
    transactions: [],
    logs: [],
    phantomProvider: null,
    phantomConnected: false,
    phantomPublicKey: null,
    tradingMode: 'paper',
};

// ============================================
// DOM Elements
// ============================================
const elements = {
    statusIndicator: document.getElementById('statusIndicator'),
    walletAddress: document.getElementById('walletAddress'),
    addressValidation: document.getElementById('addressValidation'),
    connectBtn: document.getElementById('connectBtn'),
    generateBtn: document.getElementById('generateBtn'),
    balanceOverride: document.getElementById('balanceOverride'),
    usdValue: document.getElementById('usdValue'),
    lamportValue: document.getElementById('lamportValue'),
    lastUpdateTime: document.getElementById('lastUpdateTime'),
    startBtn: document.getElementById('startBtn'),
    stopBtn: document.getElementById('stopBtn'),
    pollInterval: document.getElementById('pollInterval'),
    autoRefresh: document.getElementById('autoRefresh'),
    transactionsList: document.getElementById('transactionsList'),
    logsContainer: document.getElementById('logsContainer'),
    clearLogsBtn: document.getElementById('clearLogsBtn'),
    rpcUrl: document.getElementById('rpcUrl'),
    paperMode: document.getElementById('paperMode'),
    realMode: document.getElementById('realMode'),
    modeIndicator: document.getElementById('modeIndicator'),
};

// ============================================
// Utility Functions
// ============================================

function isValidSolanaAddress(address) {
    if (!address || typeof address !== 'string') return false;
    const base58Regex = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
    return base58Regex.test(address);
}

function formatSOL(lamports) {
    const sol = lamports / CONFIG.LAMPORTS_PER_SOL;
    return sol.toFixed(9);
}

function formatNumber(num) {
    return num.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function formatTime(date) {
    return date.toLocaleTimeString('en-US', {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
    });
}

function truncateAddress(address) {
    if (!address || address.length < 20) return address;
    return `${address.slice(0, 6)}...${address.slice(-6)}`;
}

function truncateTx(hash) {
    if (!hash || hash.length < 20) return hash;
    return `${hash.slice(0, 8)}...${hash.slice(-8)}`;
}

// ============================================
// Logging
// ============================================

function addLog(level, message) {
    const timestamp = formatTime(new Date());
    state.logs.push({ time: timestamp, level, message });

    if (state.logs.length > 50) {
        state.logs.shift();
    }

    renderLogs();
}

function logInfo(message) {
    addLog('info', message);
    console.log(`[INFO] ${message}`);
}

function logSuccess(message) {
    addLog('success', message);
    console.log(`[SUCCESS] ${message}`);
}

function logWarning(message) {
    addLog('warning', message);
    console.warn(`[WARNING] ${message}`);
}

function logError(message) {
    addLog('error', message);
    console.error(`[ERROR] ${message}`);
}

// ============================================
// Phantom Wallet Integration
// ============================================

function detectPhantom() {
    return new Promise((resolve) => {
        const timeout = setTimeout(() => {
            resolve(null);
        }, CONFIG.PHANTOM_DETECT_TIMEOUT);

        if (window.solana && window.solana.isPhantom) {
            clearTimeout(timeout);
            resolve(window.solana);
            return;
        }

        const checkProviders = () => {
            if (window.solana) {
                clearTimeout(timeout);
                resolve(window.solana);
                return true;
            }
            if (window.ethereum && window.ethereum.isPhantom) {
                clearTimeout(timeout);
                resolve(window.ethereum);
                return true;
            }
            return false;
        };

        if (!checkProviders()) {
            setTimeout(() => {
                if (!checkProviders()) {
                    clearTimeout(timeout);
                    resolve(null);
                }
            }, 500);
        }
    });
}

async function connectPhantom() {
    try {
        const phantom = await detectPhantom();

        if (!phantom) {
            logWarning('Phantom not detected. Please install Phantom wallet.');
            alert('Phantom wallet not found!\n\nPlease install Phantom wallet extension:\n1. Open Chrome\n2. Visit phantom.com\n3. Click "Add to Chrome"\n4. Create a wallet');
            return null;
        }

        state.phantomProvider = phantom;
        logInfo('Phantom detected, requesting connection...');

        const response = await phantom.connect();
        const publicKey = response.publicKey.toString();

        state.phantomConnected = true;
        state.phantomPublicKey = publicKey;

        elements.walletAddress.value = publicKey;
        renderWalletValidation();

        logSuccess(`Phantom connected: ${truncateAddress(publicKey)}`);
        await connectWallet();

        return publicKey;
    } catch (error) {
        logError(`Phantom connection failed: ${error.message}`);
        state.phantomConnected = false;
        return null;
    }
}

// ============================================
// Rendering
// ============================================

function renderStatus() {
    const { statusIndicator } = elements;
    const statusText = statusIndicator.querySelector('.status-text');

    statusIndicator.classList.remove('online', 'monitoring', 'offline', 'error');

    if (state.isMonitoring) {
        statusIndicator.classList.add('monitoring');
        statusText.textContent = 'Monitoring';
    } else if (state.isConnected) {
        statusIndicator.classList.add('online');
        statusText.textContent = 'Connected';
    } else {
        statusIndicator.classList.add('offline');
        statusText.textContent = 'Offline';
    }
}

function renderWalletValidation() {
    const { walletAddress, addressValidation } = elements;
    const address = walletAddress.value.trim();

    if (!address) {
        addressValidation.textContent = '';
        walletAddress.classList.remove('error', 'success');
        return;
    }

    if (isValidSolanaAddress(address)) {
        addressValidation.textContent = '✓ Valid Solana address';
        addressValidation.className = 'validation-msg success';
        walletAddress.classList.remove('error');
        walletAddress.classList.add('success');
    } else {
        addressValidation.textContent = '✗ Invalid address format';
        addressValidation.className = 'validation-msg error';
        walletAddress.classList.remove('success');
        walletAddress.classList.add('error');
    }
}

function renderBalance() {
    const { balanceOverride, usdValue, lamportValue, lastUpdateTime } = elements;

    balanceOverride.value = formatSOL(state.lamports);

    const solAmount = state.lamports / CONFIG.LAMPORTS_PER_SOL;
    const usd = solAmount * CONFIG.SOL_PRICE_USD;
    usdValue.textContent = `$${usd.toFixed(2)}`;

    lamportValue.textContent = formatNumber(state.lamports);
    lastUpdateTime.textContent = formatTime(new Date());
}

function renderTransactions() {
    const { transactionsList } = elements;

    if (!state.transactions.length) {
        transactionsList.innerHTML = `
            <div class="empty-state">
                No transactions yet. Connect a wallet to view history.
            </div>
        `;
        return;
    }

    transactionsList.innerHTML = state.transactions.map(tx => `
        <div class="transaction-item">
            <span class="tx-hash" title="${tx.signature}">${truncateTx(tx.signature)}</span>
            <span class="tx-amount ${tx.delta < 0 ? 'negative' : ''}">${tx.delta >= 0 ? '+' : ''}${formatSOL(Math.abs(tx.delta))} SOL</span>
            <span class="tx-time">${formatTime(new Date(tx.time * 1000))}</span>
        </div>
    `).join('');
}

function renderLogs() {
    const { logsContainer } = elements;

    logsContainer.innerHTML = state.logs.map(log => `
        <div class="log-entry ${log.level}">
            <span class="log-time">[${log.time}]</span>
            <span class="log-message">${log.message}</span>
        </div>
    `).join('');

    logsContainer.scrollTop = logsContainer.scrollHeight;
}

function renderButtons() {
    const { startBtn, stopBtn, connectBtn } = elements;

    startBtn.disabled = !state.isConnected || state.isMonitoring;
    stopBtn.disabled = !state.isMonitoring;
    connectBtn.disabled = state.isMonitoring;
}

function renderMode() {
    const { modeIndicator, paperMode, realMode } = elements;

    if (!modeIndicator || !paperMode || !realMode) return;

    const isPaper = state.tradingMode === 'paper';

    paperMode.classList.toggle('active', isPaper);
    realMode.classList.toggle('active', !isPaper);

    modeIndicator.textContent = isPaper ? 'Paper Trading' : 'Real Trading';
    modeIndicator.className = `mode-indicator ${isPaper ? 'paper' : 'real'}`;

    logInfo(`Trading mode: ${isPaper ? 'Paper Trading (simulated)' : 'Real Trading (live)'}`);
}

// ============================================
// Solana API Functions
// ============================================

async function fetchBalance(address) {
    try {
        const response = await fetch(CONFIG.RPC_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                jsonrpc: '2.0',
                id: 1,
                method: 'getBalance',
                params: [address],
            }),
        });

        const data = await response.json();

        if (data.error) {
            throw new Error(data.error.message);
        }

        return data.result.value;
    } catch (error) {
        logError(`Failed to fetch balance: ${error.message}`);
        throw error;
    }
}

async function fetchSignatures(address, limit = 10) {
    try {
        const response = await fetch(CONFIG.RPC_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                jsonrpc: '2.0',
                id: 1,
                method: 'getSignaturesForAddress',
                params: [address, { limit }],
            }),
        });

        const data = await response.json();

        if (data.error) {
            throw new Error(data.error.message);
        }

        return data.result || [];
    } catch (error) {
        logError(`Failed to fetch signatures: ${error.message}`);
        return [];
    }
}

async function generateNewWallet() {
    try {
        const array = new Uint8Array(32);
        crypto.getRandomValues(array);

        const privateKey = Array.from(array).map(b => b.toString(16).padStart(2, '0')).join('');

        logSuccess('Generated new wallet key');
        logInfo(`Private key (hex): ${privateKey}`);

        alert(`Generated new wallet!\n\nPrivate Key (HEX): ${privateKey}\n\n⚠️ SAVE THIS KEY - It cannot be recovered!`);

        return privateKey;
    } catch (error) {
        logError(`Failed to generate wallet: ${error.message}`);
        throw error;
    }
}

// ============================================
// Monitoring
// ============================================

async function updateBalance() {
    if (!state.walletAddress) return;

    try {
        const newLamports = await fetchBalance(state.walletAddress);
        const delta = newLamports - state.lamports;
        const oldBalance = state.lamports;

        state.lamports = newLamports;

        if (oldBalance > 0 && delta !== 0) {
            const direction = delta > 0 ? 'received' : 'sent';
            logInfo(`Balance ${direction}: ${formatSOL(Math.abs(delta))} SOL`);

            if (Math.abs(delta) >= 1000) {
                state.transactions.unshift({
                    signature: 'pending',
                    delta,
                    time: Date.now() / 1000,
                });

                if (state.transactions.length > 20) {
                    state.transactions.pop();
                }

                renderTransactions();
            }
        }

        renderBalance();
    } catch (error) {
        logError(`Balance update failed: ${error.message}`);
    }
}

async function startMonitoring() {
    if (!state.walletAddress || state.isMonitoring) return;

    state.isMonitoring = true;
    logSuccess('Monitoring started');

    await updateBalance();

    state.pollIntervalId = setInterval(async () => {
        if (state.autoRefresh) {
            await updateBalance();
        }
    }, state.pollInterval * 1000);

    renderStatus();
    renderButtons();
}

function stopMonitoring() {
    if (!state.isMonitoring) return;

    state.isMonitoring = false;

    if (state.pollIntervalId) {
        clearInterval(state.pollIntervalId);
        state.pollIntervalId = null;
    }

    logInfo('Monitoring stopped');
    renderStatus();
    renderButtons();
}

// ============================================
// Connection
// ============================================

async function connectWallet() {
    const address = elements.walletAddress.value.trim();

    if (!isValidSolanaAddress(address)) {
        logError('Invalid wallet address');
        return;
    }

    try {
        logInfo(`Connecting to wallet: ${truncateAddress(address)}`);

        const lamports = await fetchBalance(address);

        state.walletAddress = address;
        state.isConnected = true;
        state.lamports = lamports;

        logSuccess(`Connected to wallet: ${truncateAddress(address)}`);
        logInfo(`Initial balance: ${formatSOL(state.lamports)} SOL`);

        const signatures = await fetchSignatures(address, 5);
        if (signatures.length > 0) {
            logInfo(`Found ${signatures.length} recent transactions`);
        }

        renderStatus();
        renderBalance();
        renderButtons();
    } catch (error) {
        logError(`Connection failed: ${error.message}`);
        state.isConnected = false;
    }
}

// ============================================
// Event Handlers
// ============================================

function handleAddressInput() {
    renderWalletValidation();
    renderButtons();
}

async function handleConnect() {
    await connectWallet();
}

async function handlePhantomConnect() {
    await connectPhantom();
}

async function handleGenerate() {
    await generateNewWallet();
}

async function handleStart() {
    await startMonitoring();
}

function handleStop() {
    stopMonitoring();
}

function handlePollIntervalChange() {
    const value = parseInt(elements.pollInterval.value);

    if (value < CONFIG.MIN_POLL_INTERVAL) {
        elements.pollInterval.value = CONFIG.MIN_POLL_INTERVAL;
    } else if (value > CONFIG.MAX_POLL_INTERVAL) {
        elements.pollInterval.value = CONFIG.MAX_POLL_INTERVAL;
    }

    state.pollInterval = parseInt(elements.pollInterval.value);

    if (state.isMonitoring) {
        stopMonitoring();
        startMonitoring();
    }
}

function handleAutoRefreshChange() {
    state.autoRefresh = elements.autoRefresh.checked;
    logInfo(`Auto-refresh ${state.autoRefresh ? 'enabled' : 'disabled'}`);
}

function handleBalanceOverride() {
    const value = elements.balanceOverride.value.trim();

    let lamports;
    if (value.includes('.')) {
        const sol = parseFloat(value);
        if (isNaN(sol)) return;
        lamports = Math.round(sol * CONFIG.LAMPORTS_PER_SOL);
    } else {
        lamports = parseInt(value);
        if (isNaN(lamports)) return;
    }

    const oldLamports = state.lamports;
    state.lamports = lamports;

    if (oldLamports !== lamports) {
        logInfo(`Balance manually overridden: ${formatSOL(oldLamports)} -> ${formatSOL(lamports)} SOL`);
    }

    renderBalance();
}

function handleClearLogs() {
    state.logs = [];
    renderLogs();
    logInfo('Logs cleared');
}

function handleTradingModeChange(mode) {
    if (state.tradingMode === mode) return;
    state.tradingMode = mode;
    renderMode();
}

// ============================================
// Initialization
// ============================================

function initializeEventListeners() {
    elements.walletAddress.addEventListener('input', handleAddressInput);
    elements.walletAddress.addEventListener('keypress', async (e) => {
        if (e.key === 'Enter') await handleConnect();
    });

    elements.connectBtn.addEventListener('click', handleConnect);
    elements.generateBtn.addEventListener('click', handleGenerate);
    elements.startBtn.addEventListener('click', handleStart);
    elements.stopBtn.addEventListener('click', handleStop);
    elements.clearLogsBtn.addEventListener('click', handleClearLogs);

    elements.pollInterval.addEventListener('change', handlePollIntervalChange);
    elements.autoRefresh.addEventListener('change', handleAutoRefreshChange);

    elements.balanceOverride.addEventListener('change', handleBalanceOverride);
    elements.balanceOverride.addEventListener('keypress', (e) => {
        if (e.key === 'Enter') handleBalanceOverride();
    });

    if (elements.paperMode) {
        elements.paperMode.addEventListener('click', () => handleTradingModeChange('paper'));
    }

    if (elements.realMode) {
        elements.realMode.addEventListener('click', () => handleTradingModeChange('real'));
    }

    const phantomBtn = document.getElementById('phantomBtn');
    if (phantomBtn) {
        phantomBtn.addEventListener('click', handlePhantomConnect);
    }
}

function initializeFromURL() {
    const params = new URLSearchParams(window.location.search);
    const address = params.get('address');

    if (address && isValidSolanaAddress(address)) {
        elements.walletAddress.value = address;
        renderWalletValidation();
        logInfo(`Wallet from URL: ${truncateAddress(address)}`);
    }
}

function initialize() {
    if (elements.rpcUrl) {
        elements.rpcUrl.textContent = CONFIG.RPC_URL;
    }

    initializeEventListeners();
    initializeFromURL();

    renderStatus();
    renderButtons();
    renderLogs();
    renderMode();

    logInfo('Solana Wallet Monitor initialized');
    logInfo(`Trading mode: ${state.tradingMode === 'paper' ? 'Paper Trading (simulated)' : 'Real Trading (live)'}`);
}

document.addEventListener('DOMContentLoaded', initialize);

window.solanaMonitor = {
    state,
    CONFIG,
    connectWallet,
    connectPhantom,
    startMonitoring,
    stopMonitoring,
    fetchBalance,
};
