"auto";

/**
 * 中国移动 App 每日签到脚本（AutoJs6 版 v10）
 *
 * v10 更新（OCR 方案已实测成功，补齐降级保险）：
 *   1. OCR 视觉定位为主路径：截屏 → 识别"立即签到" → 坐标点击 → 计数验证
 *   2. 新增锚点坐标点击降级：OCR 不可用（如截屏权限丢失）时，
 *      按"距开始"文字的相对位置直接点击按钮（坐标由实测数据换算）
 *   3. 其余逻辑与 v9 一致
 *
 * 使用注意：
 *   - 只保留本文件运行，删除旧版本副本
 *   - 只点击一次运行，期间不要切换应用
 *   - 定时任务请设在手机通常已解锁的时段
 */

// ==================== 配置区 ====================

var CONFIG = {
    appName: "中国移动",
    appPackage: "com.greenpoint.android.mc10086.activity",
    launchRetries: 3,
    launchWaitMs: 12000,
    pageLoadWait: 6000,
    landingRounds: 2,        // 落地页整个流程的重试轮数
    scrollRounds: 2,         // 每轮落地页内向下滚动次数
    ocrScrollRounds: 3,      // OCR 定位时的滚动查找次数
    findTimeout: 6000,
    clickWait: 4000,
    wakeScreen: true,
    debugDump: true,
    globalTimeoutMs: 6 * 60 * 1000
};

// ==================== 匹配规则 ====================

// 签到按钮（文字精确匹配，正常路径）
var RE_BTN_EXACT = /^(立即签到|马上签到|去签到|每日签到|签到打卡|打卡|签到)$/;
// 包含"签到"的兜底匹配（要求可点击）
var RE_SIGNIN_CONTAINS = /^[\s\S]*签到[\s\S]*$/;
// 已签到状态文字
var DONE_WORDS = ["已签到", "明日再来", "重复签到", "今日已签"];
// 签到成功文字
var SUCCESS_WORDS = ["签到成功", "恭喜", "已领取"];
// 累计签到计数（用于 N → N+1 验证）
var RE_SIGN_COUNT = /已累计签到[：:]\s*(\d+)\s*次/;

// 锚点坐标点击列表（OCR 不可用时的降级方案）
// 实测数据：按钮「立即签到」中心 (365,1963)；页面回顶状态下
// 「距开始」中心 (745,2176)、「已累计签到」中心 (280,1421)，偏移由此换算
var ANCHOR_CLICK_LIST = [
    // 首选：距按钮最近（秒杀倒计时标签，仅活动期出现）
    { text: "距开始", dx: -380, dy: -213 },
    // 备用：签到计数文字，任何日期都存在
    { text: "已累计签到", dx: 85, dy: 542 }
];

// ==================== 日志与计时 ====================

var TAG = "[移动签到] ";
var T0 = Date.now();

function info(msg) {
    log(TAG + msg);
}

function failMsg(msg) {
    console.error(TAG + msg);
    toast(msg);
}

function el() {
    return "[" + Math.round((Date.now() - T0) / 1000) + "s] ";
}

function remainingMs() {
    return CONFIG.globalTimeoutMs - (Date.now() - T0);
}

// ==================== 防重复运行 ====================

(function guardSingleInstance() {
    var all = engines.all();
    if (all.length > 1) {
        toast("检测到已有脚本实例在运行，本次退出");
        console.error(TAG + "已有 " + all.length + " 个脚本引擎在运行，本次退出");
        exit();
    }
})();

// ==================== 通用工具 ====================

function wakeIfNeeded() {
    if (!CONFIG.wakeScreen) {
        return;
    }
    if (!device.isScreenOn()) {
        device.wakeUp();
        sleep(1500);
        swipe(device.width / 2, device.height * 0.85,
              device.width / 2, device.height * 0.25, 400);
        sleep(1200);
    }
    device.keepScreenOn(5 * 60 * 1000);
}

/** 点击控件：自身可点击 → 可点击父控件 → 坐标兜底 */
function clickNode(node) {
    if (!node) {
        return false;
    }
    if (node.clickable()) {
        return node.click();
    }
    var p = node.parent();
    var depth = 0;
    while (p && depth < 5) {
        if (p.clickable()) {
            return p.click();
        }
        p = p.parent();
        depth++;
    }
    var b = node.bounds();
    return click(b.centerX(), b.centerY());
}

function nodeText(node) {
    if (!node) {
        return "(空)";
    }
    return node.text() || node.desc() || "(无文字)";
}

/** 收集当前页面全部文字 */
function collectPageTexts() {
    var parts = [];
    try {
        var ts = textMatches(/[^\s]{1,50}/).find();
        for (var i = 0; i < ts.length; i++) {
            parts.push(ts[i].text());
        }
    } catch (e) { /* 忽略 */ }
    try {
        var ds = descMatches(/[^\s]{1,50}/).find();
        for (var j = 0; j < ds.length; j++) {
            var d = ds[j].desc();
            if (d) {
                parts.push(d);
            }
        }
    } catch (e) { /* 忽略 */ }
    return parts.join(" | ");
}

function containsAny(pageText, words) {
    for (var i = 0; i < words.length; i++) {
        if (pageText.indexOf(words[i]) !== -1) {
            return true;
        }
    }
    return false;
}

function getSignCount(pageText) {
    var m = pageText.match(RE_SIGN_COUNT);
    return m ? parseInt(m[1], 10) : -1;
}

function dumpDebugInfo(reason) {
    if (!CONFIG.debugDump) {
        return;
    }
    info("========== 页面诊断（" + reason + "）开始 ==========");
    info("前台包名: " + currentPackage());
    info(collectPageTexts());
    info("========== 页面诊断结束 ==========");
}

function scrollDownPage() {
    swipe(device.width / 2, device.height * 0.7,
          device.width / 2, device.height * 0.35, 500);
    sleep(1500);
}

/** 回滚到页面顶部 */
function scrollToTop() {
    swipe(device.width / 2, device.height * 0.3,
          device.width / 2, device.height * 0.8, 500);
    sleep(1000);
    swipe(device.width / 2, device.height * 0.3,
          device.width / 2, device.height * 0.8, 500);
    sleep(1000);
}

// ==================== 启动与页面导航 ====================

function launchMobileApp() {
    for (var attempt = 1; attempt <= CONFIG.launchRetries; attempt++) {
        info(el() + "第 " + attempt + " 次尝试启动 App…");
        if (app.getAppName(CONFIG.appPackage)) {
            app.launchPackage(CONFIG.appPackage);
        } else {
            info("包名无效，改用名称启动");
            app.launchApp(CONFIG.appName);
        }
        var end = Date.now() + CONFIG.launchWaitMs;
        while (Date.now() < end) {
            sleep(600);
            if (currentPackage() === CONFIG.appPackage) {
                info(el() + "App 已进入前台，等待首页加载…");
                sleep(3000);
                return true;
            }
        }
        info(el() + "本次未进入前台（当前: " + currentPackage() + "）");
    }
    return false;
}

/** 回到 App 首页（识别标志：页面有"充话费"字样） */
function ensureHome() {
    if (text("充话费").findOne(1200)) {
        return true;
    }
    back();
    sleep(2500);
    if (text("充话费").findOne(2000)) {
        return true;
    }
    back();
    sleep(2500);
    if (text("充话费").findOne(2000)) {
        return true;
    }
    launchMobileApp();
    sleep(3000);
    return text("充话费").findOne(3000) != null;
}

// ==================== 弹窗处理 ====================

function closePopups(budgetMs) {
    var end = Date.now() + (budgetMs || 3000);
    var closed = 0;
    var RE_POPUP = /^(同意并继续|开心收下|我知道了|知道了|暂不升级|以后再说|仅在使用中允许|始终允许|跳过|关闭|允许)$/;
    var RE_POPUP_C = /^[\s\S]*(同意并继续|开心收下|我知道了|知道了|暂不升级|以后再说|仅在使用中允许|始终允许|跳过|关闭|允许)[\s\S]*$/;
    while (Date.now() < end && closed < 3) {
        var n = textMatches(RE_POPUP_C).clickable(true).findOne(150)
             || descMatches(RE_POPUP_C).clickable(true).findOne(150)
             || textMatches(RE_POPUP).findOne(150)
             || descMatches(RE_POPUP).findOne(150);
        if (!n) {
            break;
        }
        clickNode(n);
        closed++;
        sleep(1000);
        if (currentPackage() !== CONFIG.appPackage) {
            info(el() + "点击弹窗后 App 退到后台，重新拉起");
            launchMobileApp();
        }
    }
    return closed;
}

function skipSplash() {
    var n = text("跳过").findOne(1500) || desc("跳过").findOne(1000);
    if (n) {
        clickNode(n);
        info(el() + "已点击跳过广告");
        sleep(2000);
    }
}

// ==================== 截屏与 OCR（视觉定位核心） ====================

var screenCaptureReady = false;

/** 请求截屏权限（首次运行会弹系统授权框，需手动允许） */
function ensureScreenCapture() {
    if (screenCaptureReady) {
        return true;
    }
    try {
        if (typeof requestScreenCapture === "function") {
            screenCaptureReady = !!requestScreenCapture();
        } else if (typeof images !== "undefined" && typeof images.requestScreenCapture === "function") {
            screenCaptureReady = !!images.requestScreenCapture();
        } else {
            info("当前环境无截屏接口");
            return false;
        }
        info(screenCaptureReady ? "已获得截屏权限" : "未获得截屏权限");
    } catch (e) {
        info("请求截屏权限异常: " + e);
    }
    return screenCaptureReady;
}

function takeScreenshot() {
    try {
        if (typeof captureScreen === "function") {
            return captureScreen();
        }
        if (typeof images !== "undefined" && typeof images.captureScreen === "function") {
            return images.captureScreen();
        }
    } catch (e) {
        info("截屏异常: " + e);
    }
    return null;
}

function getOcrModule() {
    if (typeof ocr !== "undefined" && ocr) {
        return ocr;
    }
    if (typeof $ocr !== "undefined" && $ocr) {
        return $ocr;
    }
    return null;
}

/**
 * 在截图中用 OCR 查找签到按钮
 * 返回 { kind: "button"|"done", x, y } 或 null
 */
function ocrFindSignIn(m, img) {
    var dets = null;
    var fns = ["detect", "detectContents", "recognizeTexts"];
    for (var f = 0; f < fns.length && (!dets || !dets.length); f++) {
        var fn = m[fns[f]];
        if (typeof fn !== "function") {
            continue;
        }
        try {
            var r = fn.call(m, img);
            if (r && typeof r.then === "function") {
                info("OCR 接口为异步形式，暂不支持");
                return null;
            }
            if (r && r.length) {
                dets = r;
            }
        } catch (e) {
            info("OCR " + fns[f] + " 调用异常: " + e);
        }
    }
    if (!dets || !dets.length) {
        return null;
    }
    for (var i = 0; i < dets.length; i++) {
        var d = dets[i];
        if (!d) {
            continue;
        }
        var t = "";
        try {
            t = (typeof d.getText === "function") ? d.getText() : (d.text || "");
        } catch (e) {
            try { t = d.text || ""; } catch (e2) { t = ""; }
        }
        var tt = (t + "").replace(/\s+/g, "");
        if (!tt) {
            continue;
        }
        // 取边界
        var b = null;
        try {
            b = (typeof d.getBounds === "function") ? d.getBounds() : d.bounds;
        } catch (e) {
            try { b = d.bounds; } catch (e2) { b = null; }
        }
        // 已签到状态按钮
        if (tt === "已签到" || tt.indexOf("明日再来") !== -1) {
            info("OCR 看到『" + tt + "』");
            return { kind: "done", x: 0, y: 0 };
        }
        // 签到按钮：包含"立即签到"，或整词恰为"签到"
        if (tt.indexOf("立即签到") !== -1 || tt === "签到") {
            if (b && typeof b.left === "number") {
                info("OCR 看到『" + tt + "』@ " + b.toString());
                return {
                    kind: "button",
                    x: Math.round((b.left + b.right) / 2),
                    y: Math.round((b.top + b.bottom) / 2)
                };
            }
        }
    }
    return null;
}

/** OCR 视觉定位并点击签到按钮（含滚动查找），返回 "done"|"fail"|"unavailable" */
function ocrClickSignIn(beforeCount) {
    var m = getOcrModule();
    if (!m) {
        info("OCR 模块不可用（可尝试在 AutoJs6 插件中心安装 OCR 插件）");
        return "unavailable";
    }
    if (!ensureScreenCapture()) {
        return "unavailable";
    }
    scrollToTop();
    for (var round = 1; round <= CONFIG.ocrScrollRounds; round++) {
        var img = takeScreenshot();
        if (!img) {
            info("截屏失败");
            return "fail";
        }
        var loc = ocrFindSignIn(m, img);
        try {
            if (img && img.recycle) {
                img.recycle();
            }
        } catch (e) { /* 忽略 */ }
        if (loc && loc.kind === "done") {
            info(el() + "OCR 判定今日已签到");
            return "done";
        }
        if (loc && loc.kind === "button") {
            info(el() + "OCR 定位到签到按钮 (" + loc.x + "," + loc.y + ")，点击");
            click(loc.x, loc.y);
            sleep(CONFIG.clickWait);
            closePopups(3000);
            if (verifyWithRetry(beforeCount, 3)) {
                return "done";
            }
            // 有些按钮需点两次
            click(loc.x, loc.y);
            sleep(CONFIG.clickWait);
            closePopups(3000);
            if (verifyWithRetry(beforeCount, 3)) {
                return "done";
            }
            info("OCR 定位点击后未确认成功");
            return "fail";
        }
        info(el() + "OCR 第 " + round + " 次未找到签到按钮，滚动后再试");
        scrollDownPage();
    }
    info("OCR 多轮查找未发现签到按钮");
    return "fail";
}

// ==================== 签到验证 ====================

function verifySignInResult(beforeCount) {
    var pageText = collectPageTexts();
    var afterCount = getSignCount(pageText);
    if (beforeCount >= 0 && afterCount === beforeCount + 1) {
        info(el() + "累计签到 " + beforeCount + " → " + afterCount + " 次，确认签到成功");
        return true;
    }
    if (containsAny(pageText, SUCCESS_WORDS)) {
        info(el() + "页面出现成功提示，判定成功");
        return true;
    }
    if (containsAny(pageText, DONE_WORDS)) {
        info(el() + "页面显示已签到状态，判定完成");
        return true;
    }
    return false;
}

function verifyWithRetry(beforeCount, retries) {
    for (var i = 1; i <= retries; i++) {
        if (verifySignInResult(beforeCount)) {
            return true;
        }
        if (i < retries) {
            info(el() + "第 " + i + " 次验证未通过，3 秒后重试…");
            sleep(3000);
        }
    }
    return false;
}

// ==================== 落地页签到处理 ====================

/** 在当前视口找签到按钮（文字路径）并点击 */
function findAndClickSignButton(beforeCount) {
    var btn = textMatches(RE_BTN_EXACT).findOne(CONFIG.findTimeout)
           || descMatches(RE_BTN_EXACT).findOne(2500)
           || textMatches(RE_SIGNIN_CONTAINS).clickable(true).findOne(2500);
    if (!btn) {
        return "no-button";
    }
    info(el() + "找到签到按钮: " + nodeText(btn) + "，点击");
    clickNode(btn);
    sleep(CONFIG.clickWait);
    closePopups(3000);
    if (verifyWithRetry(beforeCount, 3)) {
        return "done";
    }
    var btn2 = textMatches(RE_BTN_EXACT).findOne(3000);
    if (btn2) {
        info(el() + "检测到二次按钮，点击: " + nodeText(btn2));
        clickNode(btn2);
        sleep(CONFIG.clickWait);
        closePopups(3000);
        if (verifyWithRetry(beforeCount, 3)) {
            return "done";
        }
    }
    return "fail";
}

/** 按锚点+偏移坐标点击签到按钮并验证（OCR 不可用时的降级方案） */
function anchorClickAndVerify(beforeCount) {
    if (!ANCHOR_CLICK_LIST || !ANCHOR_CLICK_LIST.length) {
        return false;
    }
    scrollToTop();
    for (var i = 0; i < ANCHOR_CLICK_LIST.length; i++) {
        var cfg = ANCHOR_CLICK_LIST[i];
        var anchor = textContains(cfg.text).findOne(3000);
        if (!anchor) {
            info(el() + "锚点未找到: " + cfg.text + "，尝试下一锚点");
            continue;
        }
        var b = anchor.bounds();
        var x = b.centerX() + cfg.dx;
        var y = b.centerY() + cfg.dy;
        info(el() + "按锚点『" + cfg.text + "』(" + b.centerX() + "," + b.centerY() + ")偏移点击: (" + x + "," + y + ")");
        click(x, y);
        sleep(CONFIG.clickWait);
        closePopups(3000);
        if (verifyWithRetry(beforeCount, 3)) {
            return true;
        }
        info(el() + "锚点『" + cfg.text + "』点击后未确认成功");
    }
    return false;
}

function handleSignInLanding() {
    var pageText = collectPageTexts();
    info(el() + "签到落地页内容: " + pageText);

    var beforeCount = getSignCount(pageText);
    if (beforeCount >= 0) {
        info(el() + "当前本月已累计签到: " + beforeCount + " 次");
    }
    if (containsAny(pageText, DONE_WORDS)) {
        info(el() + "页面显示已签到状态");
        return true;
    }

    // 路径一：文字按钮（当前按钮为图片渲染，此路径大概率无果，保留以防改版）
    var r = findAndClickSignButton(beforeCount);
    if (r === "done") {
        return true;
    }

    // 路径二：滚动后继续找文字按钮
    for (var round = 1; round <= CONFIG.scrollRounds; round++) {
        scrollDownPage();
        var p2 = collectPageTexts();
        if (containsAny(p2, DONE_WORDS)) {
            info(el() + "滚动后显示已签到状态");
            return true;
        }
        r = findAndClickSignButton(beforeCount);
        if (r === "done") {
            return true;
        }
    }

    // 路径三：OCR 视觉定位点击（核心路径）
    var ocrResult = ocrClickSignIn(beforeCount);
    if (ocrResult === "done") {
        return true;
    }

    // 路径四：锚点坐标点击（备用）
    if (anchorClickAndVerify(beforeCount)) {
        return true;
    }

    info(el() + "所有定位方式均未完成签到");
    return false;
}

// ==================== 主流程 ====================

function main() {
    info("脚本开始（v10）");

    wakeIfNeeded();

    if (!launchMobileApp()) {
        failMsg("多次尝试后仍无法将移动 App 带到前台");
        exit();
    }
    sleep(CONFIG.pageLoadWait);
    skipSplash();

    for (var round = 1; round <= CONFIG.landingRounds; round++) {
        info(el() + "===== 第 " + round + " 轮签到尝试 =====");

        if (!ensureHome()) {
            info(el() + "无法回到首页");
            continue;
        }
        var entry = text("签到有礼").findOne(8000) || desc("签到有礼").findOne(3000);
        if (!entry) {
            info(el() + "首页未找到『签到有礼』入口");
            dumpDebugInfo("首页内容");
            continue;
        }
        info(el() + "点击首页『签到有礼』");
        clickNode(entry);
        sleep(5000);
        closePopups(3000);

        if (handleSignInLanding()) {
            finish(true, "第 " + round + " 轮");
            return;
        }

        if (remainingMs() < 45000) {
            break;
        }
        back();
        sleep(2000);
    }

    dumpDebugInfo("最终失败");
    failMsg("❌ 中国移动签到失败，请查看日志");
    sleep(1000);
    home();
    exit();
}

function finish(ok, strategy) {
    var msg = "✅ 中国移动签到完成（" + strategy + "，用时" + el() + "）";
    info(msg);
    toast(msg);
    sleep(1000);
    home();
    exit();
}

main();
