const button = document.getElementById("verify");
let failed = false;
const readyTimeout = window.setTimeout(() => notify("mihoyo-verification-error", { kind: "timeout" }), 15000);

function notify(type, details) {
  if (failed && type === "mihoyo-verification-error") return;
  if (type === "mihoyo-verification-error") failed = true;
  parent.postMessage({ type, details }, location.origin);
}

window.addEventListener("securitypolicyviolation", (event) => {
  if (/geetest|geevisit|geecdn/i.test(event.blockedURI)) {
    notify("mihoyo-verification-error", {
      kind: "csp",
      directive: event.violatedDirective,
      host: new URL(event.blockedURI).hostname,
    });
  }
});

window.addEventListener("message", function initialize(event) {
  if (event.source !== parent || event.origin !== location.origin || event.data?.type !== "mihoyo-challenge") return;
  window.removeEventListener("message", initialize);
  const challenge = event.data.challenge;
  const v4 = Boolean(challenge.captcha_id);
  const script = document.createElement("script");
  script.src = v4 ? "https://static.geetest.com/v4/gt4.js" : "https://static.geetest.com/static/js/gt.0.5.0.js";
  const fail = (kind = "captcha", error) => {
    const code = String(error?.code || error?.error_code || "").match(/^[A-Za-z0-9_-]{1,40}$/)?.[0] || "";
    notify("mihoyo-verification-error", { kind, code });
  };
  script.onerror = () => fail("script");
  script.onload = () => {
    const init = v4 ? window.initGeetest4 : window.initGeetest;
    if (typeof init !== "function") {
      fail("script");
      return;
    }
    const options = v4 ? {
      captchaId: challenge.captcha_id,
      riskType: challenge.risk_type,
      userInfo: JSON.stringify({ session_id: challenge.session_id }),
      product: "bind",
      language: "zho",
      protocol: "https://",
    } : { gt: challenge.gt, challenge: challenge.challenge, new_captcha: challenge.new_captcha,
      product: "bind", https: true, lang: "zh-cn" };
    try {
      init(options, (captcha) => {
        captcha.onReady(() => {
          window.clearTimeout(readyTimeout);
          button.disabled = false;
          notify("mihoyo-verification-ready");
        });
        captcha.onError((error) => fail("captcha", error));
        captcha.onSuccess(() => {
          const result = captcha.getValidate();
          if (!result) {
            button.disabled = false;
            notify("mihoyo-verification-error", { kind: "empty-result" });
            return;
          }
          button.disabled = true;
          notify("mihoyo-verification-complete", { result });
        });
        button.addEventListener("click", () => { if (v4) captcha.showCaptcha(); else captcha.verify(); });
      });
    } catch {
      fail("captcha");
    }
  };
  document.head.append(script);
});
