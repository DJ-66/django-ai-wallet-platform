(function () {
    "use strict";

    const PREFIX = "FANZ BTC Forever SUI payment proof v1\n";

    function requireCondition(condition, message) {
        if (!condition) throw new Error(message);
    }

    function normalizeAddress(value) {
        const address = String(value || "").trim().toLowerCase();

        requireCondition(
            /^0x[0-9a-f]{64}$/.test(address) &&
            address !== "0x" + "0".repeat(64),
            "Invalid wallet address."
        );

        return address;
    }

    function normalizeDigest(value) {
        const digest = String(value || "").trim();

        requireCondition(
            /^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(digest),
            "Invalid transaction digest."
        );

        return digest;
    }

    function createFlow(options) {
        const {
            bridge, post, orderId, saveRecovery
        } = options;

        async function connect(expectedPayer = null) {
            const wallets = bridge.rawWallets();

            const eligible = wallets.filter(wallet =>
                wallet.chains?.includes("sui:mainnet") &&
                wallet.features?.["standard:connect"] &&
                wallet.features?.["sui:signPersonalMessage"] &&
                wallet.features?.["sui:signAndExecuteTransaction"]
            );

            const wallet = (
                eligible.find(w => w.name === "Slush") ||
                eligible.find(w => w.name === "Suiet") ||
                eligible[0]
            );

            requireCondition(
                wallet,
                "No compatible SUI wallet available."
            );

            const connected = await bridge.connect(wallet.name);

            requireCondition(
                connected?.wallet === wallet.name,
                "Wallet connection mismatch."
            );

            const account = wallet.accounts.find(account =>
                account.chains?.includes("sui:mainnet") &&
                (!expectedPayer ||
                    normalizeAddress(account.address) === expectedPayer)
            );

            requireCondition(
                account,
                "Connect the original paying wallet."
            );

            return {
                wallet,
                account,
                payer: normalizeAddress(account.address)
            };
        }

        async function verifyExisting(payerValue, digestValue, selected = null) {
            const payer = normalizeAddress(payerValue);
            const digest = normalizeDigest(digestValue);

            const connection = selected || await connect(payer);

            requireCondition(
                connection.payer === payer,
                "Wallet account mismatch."
            );

            saveRecovery({ payer, digest });

            const proof = await post("proof", {
                payer_address: payer,
                tx_digest: digest
            });

            requireCondition(
                proof.ok === true &&
                proof.order_id === orderId &&
                proof.payer_address === payer &&
                typeof proof.message === "string" &&
                proof.message.startsWith(PREFIX),
                "Invalid payment proof."
            );

            const feature = connection.wallet.features[
                "sui:signPersonalMessage"
            ];

            const signed = await feature.signPersonalMessage({
                account: connection.account,
                message: new TextEncoder().encode(proof.message)
            });

            requireCondition(
                typeof signed?.signature === "string" &&
                signed.signature.length > 0,
                "Wallet proof signature unavailable."
            );

            const result = await post("verify", {
                payer_address: payer,
                tx_digest: digest,
                signature: signed.signature
            });

            requireCondition(
                result.ok === true &&
                result.order_id === orderId &&
                ["paid", "prepared", "submitted", "confirmed", "reorg"]
                    .includes(result.status),
                "Payment not independently verified."
            );

            return result;
        }

        async function pay() {
            const connection = await connect();

            const attempt = await post("begin", {
                payer_address: connection.payer
            });

            requireCondition(
                attempt.ok === true &&
                attempt.order_id === orderId &&
                attempt.payer_address === connection.payer &&
                attempt.network === "mainnet",
                "Invalid wallet payment attempt."
            );

            if (
                attempt.recovery_only === true ||
                attempt.can_submit_wallet_payment !== true
            ) {
                return { recoveryOnly: true };
            }

            const recipient = normalizeAddress(
                attempt.recipient_address
            );

            const amount = String(attempt.amount_mist || "");

            requireCondition(
                /^[0-9]{1,20}$/.test(amount) &&
                BigInt(amount) > 0n &&
                BigInt(amount) <= 18446744073709551615n,
                "Invalid payment amount."
            );

            requireCondition(
                Number.isFinite(Date.parse(attempt.expires_at)) &&
                Date.parse(attempt.expires_at) > Date.now(),
                "Payment quote expired."
            );

            const payment = await bridge.paySui({
                walletName: connection.wallet.name,
                recipientAddress: recipient,
                amountMist: amount,
                expectedAccountAddress: connection.payer
            });

            const digest = normalizeDigest(payment?.digest);

            // Preserve recovery information before requesting
            // any further signature or server verification.
            saveRecovery({
                payer: connection.payer,
                digest
            });

            requireCondition(
                normalizeAddress(payment.account) === connection.payer,
                "Payment wallet mismatch."
            );

            return verifyExisting(
                connection.payer,
                digest,
                connection
            );
        }

        return { pay, verifyExisting };
    }

    if (
        typeof module !== "undefined" &&
        module.exports
    ) {
        module.exports = {
            createFlow,
            normalizeAddress,
            normalizeDigest
        };
        return;
    }

    function initialize() {
        const panel = document.getElementById("btc-sui-wallet");

        if (!panel || panel.dataset.initialized) return;

        panel.dataset.initialized = "yes";

        const bridge = window.FANZSuiWallet;
        const payButton = document.getElementById("btc-sui-wallet-pay");
        const recoverButton = document.getElementById("btc-sui-recovery-verify");
        const recovery = document.getElementById("btc-sui-recovery");
        const payerInput = document.getElementById("btc-sui-recovery-payer");
        const digestInput = document.getElementById("btc-sui-recovery-digest");
        const status = document.getElementById("btc-sui-wallet-status");

        const copy = ({
            en: {
                connecting: "Connecting to SUI wallet…",
                verifying: "Verifying payment…",
                recovery: "Recovery required. Do not send another payment.",
                success: "Payment verified.",
                unavailable: "Compatible SUI wallet unavailable."
            },
            es: {
                connecting: "Conectando billetera SUI…",
                verifying: "Verificando pago…",
                recovery: "Recuperación requerida. No envíes otro pago.",
                success: "Pago verificado.",
                unavailable: "Billetera SUI compatible no disponible."
            },
            pt: {
                connecting: "Conectando carteira SUI…",
                verifying: "Verificando pagamento…",
                recovery: "Recuperação necessária. Não envie outro pagamento.",
                success: "Pagamento verificado.",
                unavailable: "Carteira SUI compatível indisponível."
            }
        })[panel.dataset.lang] || {
            connecting: "Connecting wallet…",
            verifying: "Verifying payment…",
            recovery: "Recovery required. Do not pay again.",
            success: "Payment verified.",
            unavailable: "Wallet unavailable."
        };

        function setStatus(message) {
            if (status) status.textContent = message;
        }

        if (!bridge || typeof bridge.rawWallets !== "function") {
            setStatus(copy.unavailable);
            return;
        }

        const csrf = panel.querySelector(
            '[name="csrfmiddlewaretoken"]'
        ).value;

        const orderId = panel.dataset.orderId;

        const storageKey = "fanz-btc-sui-recovery:" + orderId;

        const endpoints = {
            begin: panel.dataset.beginUrl,
            proof: panel.dataset.proofUrl,
            verify: panel.dataset.verifyUrl
        };

        function saveRecovery(details) {
            payerInput.value = details.payer;
            digestInput.value = details.digest;

            if (recovery) recovery.open = true;

            try {
                sessionStorage.setItem(
                    storageKey, JSON.stringify(details)
                );
            } catch (_) {
                // Manual recovery remains available.
            }
        }

        try {
            const saved = JSON.parse(
                sessionStorage.getItem(storageKey) || "null"
            );

            if (saved) {
                saveRecovery({
                    payer: normalizeAddress(saved.payer),
                    digest: normalizeDigest(saved.digest)
                });

                if (payButton) payButton.disabled = true;
            }
        } catch (_) {}

        async function post(stage, values) {
            const url = new URL(
                endpoints[stage], window.location.href
            );

            requireCondition(
                url.origin === window.location.origin,
                "Invalid payment endpoint."
            );

            const response = await fetch(url, {
                method: "POST",
                credentials: "same-origin",
                redirect: "error",
                cache: "no-store",
                headers: {
                    "X-CSRFToken": csrf
                },
                body: new URLSearchParams(values)
            });

            const result = await response.json();

            requireCondition(
                response.ok && result.ok === true,
                "Payment request unavailable."
            );

            return result;
        }

        const flow = createFlow({
            bridge,
            post,
            orderId,
            saveRecovery
        });

        let busy = false;

        async function finish(action) {
            if (busy) return;

            busy = true;

            if (payButton) payButton.disabled = true;
            if (recoverButton) recoverButton.disabled = true;

            try {
                const result = await action();

                if (result.recoveryOnly) {
                    setStatus(copy.recovery);
                    if (recovery) recovery.open = true;
                    return;
                }

                try {
                    sessionStorage.removeItem(storageKey);
                } catch (_) {}

                setStatus(copy.success);

                window.location.reload();

            } catch (_) {
                // Never automatically repeat a wallet transfer.
                setStatus(copy.recovery);

                if (recovery) recovery.open = true;

            } finally {
                busy = false;

                if (recoverButton) {
                    recoverButton.disabled = false;
                }
            }
        }

        if (payButton) {
            payButton.disabled =
                panel.dataset.recoveryOnly === "true" ||
                Boolean(digestInput.value);

            payButton.addEventListener("click", function () {
                setStatus(copy.connecting);
                finish(() => flow.pay());
            });
        }

        if (recoverButton) {
            recoverButton.disabled = false;

            recoverButton.addEventListener("click", function () {
                setStatus(copy.verifying);

                finish(() => flow.verifyExisting(
                    payerInput.value,
                    digestInput.value
                ));
            });
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initialize);
    } else {
        initialize();
    }
})();
