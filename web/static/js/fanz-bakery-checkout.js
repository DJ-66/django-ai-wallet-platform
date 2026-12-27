const root = document.getElementById("bakery-sui-checkout");

if (root) {
  const select = document.getElementById("bakery-wallet");
  const pay = document.getElementById("bakery-pay");
  const verify = document.getElementById("bakery-verify");
  const recovery = document.getElementById("bakery-recovery");
  const digestInput = document.getElementById("bakery-digest");
  const status = document.getElementById("bakery-status");
  const csrf = root.querySelector('[name="csrfmiddlewaretoken"]').value;

  const storageKey = "fanz-bakery-digest-" + root.dataset.order;
  let expectedPayer = root.dataset.payer;
  let busy = false;

  try {
    digestInput.value = sessionStorage.getItem(storageKey) || "";
  } catch {}

  function wallets() {
    return (window.FANZSuiWallet?.rawWallets() || []).filter(wallet =>
      wallet.chains.includes("sui:mainnet") &&
      wallet.features["standard:connect"] &&
      wallet.features["sui:signAndExecuteTransaction"] &&
      wallet.features["sui:signPersonalMessage"]
    );
  }

  function refresh() {
    select.replaceChildren();
    for (const wallet of wallets()) {
      select.add(new Option(wallet.name, wallet.name));
    }
    if (!select.options.length) {
      status.textContent = "No compatible SUI wallet detected.";
    }
  }

  async function post(url, values) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRFToken": csrf,
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: new URLSearchParams(values),
    });

    const result = await response.json();

    if (!response.ok) {
      throw new Error(result.error || "Checkout request failed.");
    }

    return result;
  }

  async function connect(requiredAddress = "") {
    const wallet = wallets().find(w => w.name === select.value);

    if (!wallet) {
      throw new Error("Choose a compatible SUI wallet.");
    }

    await wallet.features["standard:connect"].connect();

    const account = wallet.accounts.find(a =>
      a.chains.includes("sui:mainnet") &&
      (!requiredAddress ||
        a.address.toLowerCase() === requiredAddress.toLowerCase())
    );

    if (!account) {
      throw new Error("Connect the original paying wallet.");
    }

    return { wallet, account };
  }

  async function verifyExisting() {
    const digest = digestInput.value.trim();

    if (!digest) {
      throw new Error("Enter the original SUI transaction digest.");
    }

    const { wallet, account } = await connect(expectedPayer);
    const payer = account.address.toLowerCase();

    const proof = await post(root.dataset.message, {
      tx_digest: digest,
      payer_address: payer,
    });

    const signed = await wallet.features[
      "sui:signPersonalMessage"
    ].signPersonalMessage({
      account,
      message: new TextEncoder().encode(proof.message),
    });

    if (!signed.signature) {
      throw new Error("Wallet signature unavailable.");
    }

    await post(root.dataset.verify, {
      tx_digest: digest,
      payer_address: payer,
      signature: signed.signature,
    });

    try {
      sessionStorage.removeItem(storageKey);
    } catch {}

    window.location.reload();
  }

  async function protectedAction(action, startingPayment = false) {
    if (busy) return;
    busy = true;
    verify.disabled = true;
    if (pay) pay.disabled = true;

    try {
      await action();
    } catch (error) {
      status.textContent = error.message +
        (startingPayment ? " Reload the order before trying again." : "");
    } finally {
      busy = false;
      verify.disabled = false;
      if (pay && !startingPayment && !expectedPayer) {
        pay.disabled = false;
      }
    }
  }

  pay?.addEventListener("click", () => protectedAction(async () => {
    const { wallet, account } = await connect();
    const payer = account.address.toLowerCase();

    const quote = await post(root.dataset.begin, {
      payer_address: payer,
      recipient: root.dataset.recipient,
      amount_mist: root.dataset.amount,
    });

    expectedPayer = payer;
    recovery.hidden = false;

    if (
      quote.recipient_address !== root.dataset.recipient ||
      quote.amount_mist !== root.dataset.amount ||
      quote.payer_address !== payer ||
      !Number.isFinite(Date.parse(quote.expires_at)) ||
      Date.parse(quote.expires_at) <= Date.now()
    ) {
      throw new Error("Payment quote unavailable or changed.");
    }

    status.textContent = "Confirm the SUI transfer in your wallet.";

    const result = await window.FANZSuiWallet.paySui({
      walletName: wallet.name,
      recipientAddress: quote.recipient_address,
      amountMist: quote.amount_mist,
      expectedAccountAddress: payer,
    });

    digestInput.value = result.digest;

    try {
      sessionStorage.setItem(storageKey, result.digest);
    } catch {}

    status.textContent = "Transaction submitted. Verify the original payment.";

    await verifyExisting();
  }, true));

  verify.addEventListener("click", () =>
    protectedAction(verifyExisting)
  );

  document.getElementById("bakery-refresh-wallets")
    .addEventListener("click", refresh);

  refresh();
}
