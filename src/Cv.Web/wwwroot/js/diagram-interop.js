/*
    Lazy Mermaid loader.

    Mermaid is ~3.5MB unminified-equivalent, which is far too much to put in front of a
    recruiter who may never open a diagram. So it is fetched only when a case study
    diagram is actually revealed, and never on first paint.

    The bundled build assigns itself to an esbuild namespace object rather than a
    documented global, so the loader probes the known candidates instead of assuming
    one. If none is found, the caller falls back to showing the diagram source.
*/

let loader = null;

function findMermaid() {
    if (window.mermaid?.render) {
        return window.mermaid;
    }

    // esbuild namespace form used by the bundled dist/mermaid.min.js.
    const ns = window.__esbuild_esm_mermaid_nm;
    if (ns?.mermaid?.render) {
        return ns.mermaid;
    }
    if (ns?.mermaid?.default?.render) {
        return ns.mermaid.default;
    }

    return null;
}

function loadScriptOnce() {
    if (loader) {
        return loader;
    }

    loader = new Promise((resolve, reject) => {
        const existing = findMermaid();
        if (existing) {
            resolve(existing);
            return;
        }

        const script = document.createElement('script');
        script.src = 'lib/mermaid/mermaid.min.js';
        script.onload = () => {
            const mermaid = findMermaid();
            if (mermaid) {
                resolve(mermaid);
            } else {
                reject(new Error('Mermaid loaded but no usable global was found.'));
            }
        };
        script.onerror = () => reject(new Error('Failed to load lib/mermaid/mermaid.min.js'));
        document.head.appendChild(script);
    });

    return loader;
}

/*
    The palette is read from the page's computed --hl-* tokens at render time, so the
    diagram always reads on the ground it is drawn over — dark, light, and an explicit
    [data-theme] override all resolve through the same computed values. Mermaid bakes
    theme colours into the SVG at render time, so a theme change means a redraw (below).
*/
function themeVariables() {
    const styles = getComputedStyle(document.documentElement);
    const read = (name) => (styles.getPropertyValue(name) || '').trim();

    return {
        background: read('--hl-surface-1'),
        fontFamily: 'inherit',
        // Both the generic names and the flowchart-specific ones: which set a given
        // Mermaid build consults varies, and a stale default on any of them draws a
        // white node on a dark page.
        primaryColor: read('--hl-surface-3'),
        primaryBorderColor: read('--hl-line'),
        primaryTextColor: read('--hl-text-1'),
        secondaryColor: read('--hl-surface-2'),
        secondaryBorderColor: read('--hl-line'),
        secondaryTextColor: read('--hl-text-2'),
        tertiaryColor: read('--hl-surface-4'),
        tertiaryBorderColor: read('--hl-line'),
        tertiaryTextColor: read('--hl-text-3'),
        mainBkg: read('--hl-surface-3'),
        nodeBorder: read('--hl-line'),
        textColor: read('--hl-text-3'),
        lineColor: read('--hl-text-4'),
        edgeLabelBackground: read('--hl-bg'),
        clusterBkg: read('--hl-surface-2'),
        clusterBorder: read('--hl-line'),
        titleColor: read('--hl-text-1'),
    };
}

/*
    Diagrams already on screen when the viewer flips their theme would otherwise keep
    the palette they were drawn with — a dark diagram stranded on a light page. Mermaid
    bakes theme colours into the SVG at render time, so the only fix is to redraw. The
    OS-level change is watched through matchMedia; the site's explicit toggle writes
    [data-theme] on <html>, so that attribute is watched too.
*/
const drawn = new Map();
let themeWatcherAttached = false;

function watchThemeOnce() {
    if (themeWatcherAttached) {
        return;
    }

    const redrawAll = () => {
        for (const [element, entry] of drawn) {
            // Elements removed from the DOM (diagram collapsed) are dropped rather than redrawn.
            if (element.isConnected) {
                draw(element, entry.id, entry.definition);
            } else {
                drawn.delete(element);
            }
        }
    };

    themeWatcherAttached = true;
    window.matchMedia?.('(prefers-color-scheme: dark)').addEventListener?.('change', redrawAll);
    new MutationObserver(redrawAll).observe(document.documentElement, {
        attributes: true,
        attributeFilter: ['data-theme'],
    });
}

async function draw(element, id, definition) {
    // The mark behind the "scroll sideways" line: cleared before every draw, so a
    // redraw (a theme change) never keeps a verdict the new size contradicts.
    delete element.dataset.overflow;

    const mermaid = await loadScriptOnce();

    mermaid.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        theme: 'base',
        themeVariables: themeVariables(),
        fontFamily: 'inherit',
    });

    // innerHTML is safe here on two counts: the definition comes from cv.json, which
    // is author-controlled content committed to this repository and never user input;
    // and securityLevel 'strict' makes Mermaid sanitize its own output. If this ever
    // renders a definition supplied at runtime, it must be sanitized before this line.
    //
    // The id is suffixed because Mermaid refuses to reuse an id already in the document,
    // which a theme-change redraw would otherwise do.
    const { svg } = await mermaid.render(`mermaid-${id}-${Date.now()}`, definition);
    element.innerHTML = svg;

    const rendered = element.querySelector('svg');
    if (rendered) {
        rendered.removeAttribute('width');
        rendered.style.height = 'auto';
        // A diagram wider than its card renders at natural size and pans inside the
        // canvas's .scroll-x instead of shrinking to fit — the payment graph squeezed
        // into a ~700px card was drawing its labels near 8px. That pan is invisible
        // without a cue, so the box is marked and the site's stylesheet shows a line
        // under a marked box (ArchitectureDiagram.razor prints it).
        const natural = rendered.viewBox?.baseVal?.width ?? 0;
        if (natural > element.clientWidth) {
            rendered.style.maxWidth = 'none';
            rendered.style.width = `${Math.ceil(natural)}px`;
            element.dataset.overflow = '1';
        } else {
            // A diagram that fits shrinks with its box but never grows past its own
            // width. With a bare 100% it stretched to fill the box: a 359px graph was
            // drawn at twice its size on desktop.
            rendered.style.maxWidth = `${Math.ceil(natural)}px`;
        }
    }

    drawn.set(element, { id, definition });
}

/**
 * Renders Mermaid source into the given element.
 * @returns {Promise<boolean>} true if a diagram was drawn, false if the caller should
 *          fall back to showing the source.
 */
export async function renderDiagram(element, id, definition) {
    if (!element || !definition) {
        return false;
    }

    try {
        await draw(element, id, definition);
        watchThemeOnce();
        return true;
    } catch (error) {
        console.warn('Diagram rendering unavailable:', error);
        return false;
    }
}
