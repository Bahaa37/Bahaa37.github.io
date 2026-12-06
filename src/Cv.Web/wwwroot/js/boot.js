/*
    Boots the WebAssembly runtime late, on purpose.

    The page a person reads is prerendered HTML with its stylesheet inlined: it is
    complete — navigable, themable, downloadable — before any of this runs. What the
    runtime adds is the app's own rendering, motion reveals and the architecture
    diagrams, so it is started once the browser is idle instead of ahead of first
    paint. Nothing on the page is waiting for it.

    On a connection that asks to save data, or that reports 2G, the runtime is never
    started. A visitor on such a connection gets the whole site as static pages —
    which is everything a CV reader needs — instead of a ~2 MB download they did
    not ask for. The site's own bar is that content is visible in under a second;
    this file exists to keep that true while the runtime loads behind it.
*/
(function () {
    "use strict";

    var started = false;

    /*
        The handover. Blazor renders into #app, and its first render of any page is a
        "Loading…" placeholder while the CV data is fetched: a visitor who had been
        reading the static page for seconds watched it vanish, then come back. So the
        static page is moved out of #app into a sibling before the runtime starts,
        Blazor renders into a hidden #app, and only once that render has real content
        (a page heading and no loading placeholder) does one synchronous swap happen,
        before the next paint. If the runtime never gets there, the static page simply
        stays: it is the product, not a placeholder.

        The nodes are MOVED, not cloned, so the console, tabs and theme switch keep
        their listeners while the runtime loads behind them.

        Two things of the reader's own are carried across the swap. Their place on
        the page: the same offset, or the section the address names when there is
        one, because a fragment names content and the two pages differ in height.
        And what they had reached with the keyboard: moving the nodes takes a
        focused control along, the browser answers by dropping focus to <body>, so
        the control's address is noted first, read again at the swap (the runtime
        takes seconds, and the reader may have tabbed on since), and focus is
        returned to its counterpart after it.
    */

    function flatten(text) {
        return text.replace(/\s+/g, " ").trim();
    }

    /*
        What identifies a control across the swap. The static page and the app's
        render are two DOM trees built from the same content, so the element itself
        (gone with the static page) says nothing; its address does.
    */
    function describeControl(element) {
        if (!element || element === document.body || element.nodeType !== 1) { return null; }

        return {
            tag: element.tagName,
            id: element.id || "",
            href: element.getAttribute("href"),
            label: flatten(element.getAttribute("aria-label") || ""),
            text: flatten(element.textContent || "")
        };
    }

    /*
        The counterpart is the first control of the same kind with the same address:
        an id both pages carry, or else the same href and the same label (the theme
        switch has no text, only an aria-label). Anything less would guess: a
        control that cannot be matched this way is left alone, and focus stays where
        the browser put it.
    */
    function findControl(key) {
        if (!key) { return null; }

        if (key.id) {
            var byId = document.getElementById(key.id);
            if (byId && byId.tagName === key.tag) { return byId; }
        }

        if (key.href === null && !key.label && !key.text) { return null; }

        var candidates = document.getElementsByTagName(key.tag);
        for (var i = 0; i < candidates.length; i++) {
            var candidate = candidates[i];
            if (key.href !== null && candidate.getAttribute("href") !== key.href) { continue; }
            if (key.label && flatten(candidate.getAttribute("aria-label") || "") !== key.label) { continue; }
            if (key.text && flatten(candidate.textContent || "") !== key.text) { continue; }
            return candidate;
        }

        return null;
    }

    /*
        The element a fragment address names. A fragment names content, not a pixel:
        the static page and the app's render differ in height, so the same offset
        lands on something else. On a page opened at /#timeline the Experience
        heading must be at the top after the swap too, not the section that happens
        to sit at the old offset.
    */
    function fragmentTarget() {
        var hash = window.location.hash || "";
        if (hash.length < 2) { return null; }

        var id = hash.slice(1);
        try {
            id = decodeURIComponent(id);
        } catch (e) {
            // A malformed escape is looked up as written, and simply matches nothing.
        }

        return document.getElementById(id);
    }

    function holdStaticPage() {
        var app = document.getElementById("app");
        if (!app || !app.querySelector(".prerendered")) { return; } // dev server: nothing to hold

        // Read before the loop below moves anything: the move is what loses the focus.
        var heldFocus = describeControl(document.activeElement);

        // A pointer press after the move is the reader's own doing. Focus found on
        // <body> at the swap, after one, was left there on purpose: not by the move,
        // and not to be put back on the control the reader has since left.
        var pressed = false;
        function onPress() { pressed = true; }

        var shell = document.createElement("div");
        shell.id = "app-static";
        var nodes = Array.prototype.slice.call(app.childNodes);
        for (var i = 0; i < nodes.length; i++) {
            var node = nodes[i];
            // The loading spinner stays behind in #app; it never shows, #app is hidden.
            if (node.nodeType === 1 && /\bloading-progress/.test(node.getAttribute("class") || "")) { continue; }
            shell.appendChild(node);
        }
        app.parentNode.insertBefore(shell, app);
        app.hidden = true;
        document.addEventListener("pointerdown", onPress, true);

        function rendered() {
            return app.querySelector("h1") && !app.querySelector(".booting, .loading");
        }

        var observer = new MutationObserver(function () {
            if (!rendered()) { return; }
            observer.disconnect();
            document.removeEventListener("pointerdown", onPress, true);
            // The runtime takes seconds, and the reader may have tabbed on in that
            // time: focus that never met the move above is read here instead, and it
            // is the later of the two addresses that counts.
            var reached = describeControl(document.activeElement);
            if (reached) {
                heldFocus = reached;
            } else if (pressed) {
                heldFocus = null;
            }

            var y = window.scrollY || window.pageYOffset || 0;
            app.hidden = false;
            shell.parentNode.removeChild(shell);
            // Looked up only now: until the static page went, the same id named its
            // section, and a scroll to a node that has left the document does nothing.
            var target = fragmentTarget();
            if (!target) {
                window.scrollTo(0, y);
            }
            // Everything already on screen must simply be there: no fade-ins, no replayed entrance.
            if (window.Hairline && window.Hairline.settle) { window.Hairline.settle(document); }
            if (target) {
                // After that hand-off, which gives the page its final height (the kit
                // hides the inactive tab panels): the section is measured where it rests.
                target.scrollIntoView({ block: "start" });
            }
            // Last, so that nothing the runtime does while rendering behind the saved
            // page can take the focus again. The app's own chrome lands a render or
            // two after its content does (the wordmark and the dock wait for the
            // data), so a counterpart that is not there yet is looked for again,
            // briefly. The moment anything else holds the focus the reader has moved
            // on, and it is theirs.
            var attempts = 0;
            function restoreFocus() {
                if (!heldFocus || document.activeElement !== document.body) { return; }
                var control = findControl(heldFocus);
                if (control) {
                    control.focus();
                } else if (++attempts < 20) {
                    window.setTimeout(restoreFocus, 50);
                }
            }
            restoreFocus();
        });
        observer.observe(app, { childList: true, subtree: true });
    }

    function start() {
        if (started || typeof Blazor === "undefined") { return; }
        started = true;
        holdStaticPage();
        Blazor.start();
    }

    function dataSaverActive() {
        var connection = navigator.connection
            || navigator.mozConnection
            || navigator.webkitConnection;
        if (!connection) { return false; }
        if (connection.saveData) { return true; }
        // Matches "2g" and "slow-2g".
        return (connection.effectiveType || "").indexOf("2g") !== -1;
    }

    window.addEventListener("load", function () {
        if (dataSaverActive()) { return; }

        if (typeof window.requestIdleCallback === "function") {
            window.requestIdleCallback(start, { timeout: 4000 });
        } else {
            window.setTimeout(start, 1200);
        }
    });
})();
