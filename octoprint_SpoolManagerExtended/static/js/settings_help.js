/**
 * "?" help icons in the settings. This file and css/settings_help.css are the same in
 * all of Ajimaru's plugins except for the prefix, which keeps plugins with different
 * versions of it from getting in each other's way. The icons come from the help()
 * macro at the top of the settings template.
 */
(function () {
    "use strict";

    const PREFIX = "spoolmanager_help";
    const ICON = "." + PREFIX;
    const MARGIN = 8;
    const GAP = 10;

    let activeIcon = null;

    /**
     * Return the bubble that shows the help text, creating it on first use. It sits in
     * the body, so neither the dialog's scroll area nor a dimmed section affects it.
     *
     * @returns {HTMLElement} The bubble.
     */
    function getBubble() {
        let bubble = document.getElementById(PREFIX + "_bubble");
        if (!bubble) {
            bubble = document.createElement("div");
            bubble.id = PREFIX + "_bubble";
            bubble.setAttribute("role", "tooltip");
            document.body.appendChild(bubble);
        }
        return bubble;
    }

    /**
     * Place the bubble above an icon, or below it without enough room above, and keep it
     * inside the window.
     *
     * @param {HTMLElement} icon - The icon whose help is shown.
     */
    function placeBubble(icon) {
        const bubble = getBubble();
        const rect = icon.getBoundingClientRect();
        const center = rect.left + rect.width / 2;
        const width = bubble.offsetWidth;
        const left = Math.max(
            MARGIN,
            Math.min(center - width / 2, window.innerWidth - width - MARGIN)
        );
        const above = rect.top - bubble.offsetHeight - GAP;
        const below = above < MARGIN;
        bubble.classList.toggle(PREFIX + "_below", below);
        bubble.style.left = left + "px";
        bubble.style.top = (below ? rect.bottom + GAP : above) + "px";
        // The arrow keeps pointing at the icon when the bubble had to move sideways.
        const arrow = Math.max(GAP, Math.min(center - left, width - GAP));
        bubble.style.setProperty("--help-arrow-x", arrow + "px");
    }

    /**
     * Hide the bubble.
     */
    function hideHelp() {
        if (!activeIcon) return;
        activeIcon.removeAttribute("aria-describedby");
        activeIcon = null;
        getBubble().classList.remove(PREFIX + "_visible");
    }

    /**
     * Show the help text of an icon.
     *
     * @param {HTMLElement} icon - The hovered, focused or tapped icon.
     */
    function showHelp(icon) {
        const text = icon.querySelector(ICON + "_text");
        if (!text) return;
        hideHelp();
        const bubble = getBubble();
        bubble.replaceChildren(...text.cloneNode(true).childNodes);
        activeIcon = icon;
        icon.setAttribute("aria-describedby", bubble.id);
        placeBubble(icon);
        bubble.classList.add(PREFIX + "_visible");
    }

    $(document)
        .on("mouseenter focusin", ICON, function () {
            showHelp(this);
        })
        .on("mouseleave focusout", ICON, hideHelp)
        // An icon inside a checkbox label must not switch the checkbox.
        .on("click", ICON, function (event) {
            event.preventDefault();
            showHelp(this);
        })
        .on("hide hidden show shown", hideHelp);

    // Scroll events do not bubble, so the dialog's are caught on their way down.
    document.addEventListener(
        "scroll",
        function () {
            if (activeIcon) placeBubble(activeIcon);
        },
        true
    );
})();
