function loginomUI(method, a) {
    const norm = s => String(s || "").replace(/\s+/g, " ").trim();
    const shown = e => !!e && e.getClientRects().length > 0 &&
        getComputedStyle(e).visibility !== "hidden" && e.getBoundingClientRect().width > 0;
    const all = (root, selector) => [...root.querySelectorAll(selector)].filter(shown);
    const rect = e => e.getBoundingClientRect();
    const disabled = e => !!e.closest(".x-item-disabled,[aria-disabled=true],:disabled");
    const caption = e => norm(e.getAttribute("aria-label") || e.getAttribute("data-qtip") ||
        e.title || e.placeholder || e.innerText || e.textContent);
    const dialogs = all(document, ".x-window").filter(e => !e.closest(".x-hide-offsets"));
    const dialog = dialogs.at(-1);
    const root = dialog || document;
    const status = () => ({
        title: document.title, ready: !!document.querySelector(".bg-logo-button"),
        graph_ready: !!all(root, "svg").find(e => e.querySelector("image")),
        dialog: dialog ? norm(dialog.innerText).slice(0, 900) : ""
    });
    if (method === "status") return status();

    // Element references are valid only in the document that issued them.
    const cache = window.__loginomMcpRefs ||= {prefix: Math.random().toString(36).slice(2, 8),
        next: 0, ids: new WeakMap(), refs: new Map()};
    function ref(e) {
        if (!cache.ids.has(e)) {
            const id = cache.prefix + "-" + (++cache.next);
            cache.ids.set(e, id);
            cache.refs.set(id, new WeakRef(e));
            if (cache.next % 500 === 0)
                for (const [k,v] of cache.refs) if (!v.deref()?.isConnected) cache.refs.delete(k);
        }
        return cache.ids.get(e);
    }
    const matches = text => norm(text).toLocaleLowerCase().includes(norm(a.query).toLocaleLowerCase());
    const page = items => ({total: items.length, offset: a.offset || 0,
        items: items.slice(a.offset || 0, (a.offset || 0) + (a.limit || 20))});
    const imageName = e => (e.href?.baseVal || "").split("/").pop().replace(/\.svg$/, "");
    const graph = all(root, "svg").find(e => e.querySelector('image'));
    function nodes() {
        if (!graph) return [];
        return all(graph, "image").filter(e => e.href.baseVal.includes("/vendors/")).map(icon => {
            let group = icon.parentElement.nextElementSibling;
            let label = "";
            const ports = [];
            while (group) {
                const img = group.querySelector("image");
                if (img?.href.baseVal.includes("/vendors/")) break;
                const title = group.querySelector("foreignObject div");
                if (!label && title) label = norm(title.innerText || title.textContent);
                if (img?.href.baseVal.includes("/ports/")) ports.push({ref: ref(img), port: imageName(img)});
                group = group.nextElementSibling;
            }
            return {ref: ref(icon), title: label || imageName(icon), component: imageName(icon), ports};
        });
    }
    function controls() {
        const hit = new Set();
        const items = [];
        const selector = "a.x-btn,a.x-menu-item-link,.x-tab,.x-form-trigger:not(.x-form-trigger-default-hidden)," +
            ".x-tool,.x-grid-cell-inner,.x-list-plain li,input:not([type=hidden]),textarea,select,button," +
            "[role=option],[contenteditable=true],.x-boundlist-item,.x-form-cb-label";
        for (const e of all(root, selector)) {
            if (e.closest(".x-tree-panel") && !dialog) continue;
            if (hit.has(e)) continue;
            hit.add(e);
            const field = e.matches("input,textarea,select,[contenteditable=true]");
            const toolIcon = e.querySelector(".x-tool-img");
            const toolName = toolIcon && [...toolIcon.classList].find(c => /^x-tool-(close|expand|collapse|maximize|restore)$/.test(c));
            const label = (field ? norm(e.labels?.[0]?.innerText || e.getAttribute("aria-label") ||
                e.getAttribute("placeholder") || e.name || e.type) : caption(e)) || toolName || norm(e.className).split(" ")[0];
            if (!label || !matches(label)) continue;
            const item = {ref: ref(e), label: label.slice(0, 150)};
            if (field) item.field = true;
            if (disabled(e)) item.disabled = true;
            items.push(item);
        }
        return items;
    }
    if (method === "view") {
        const common = status();
        if (a.section === "graph") {
            const items = nodes().filter(n => matches(n.title + " " + n.component));
            return {...common, canvas: graph ? {ref: ref(graph), width: Math.round(rect(graph).width),
                height: Math.round(rect(graph).height)} : null, ...page(items)};
        }
        if (a.section === "palette") {
            const rows = all(root, ".x-tree-node-text").map(e => {
                const component = [...(e.previousElementSibling?.classList || [])]
                    .find(c => c.startsWith("bg-vendor-icon-"))?.slice(15) || "";
                return {ref: ref(e), label: caption(e), component};
            }).filter(r => matches(r.label + " " + r.component));
            return {...common, ...page(rows)};
        }
        if (a.section === "text") {
            const s = (root.body || root).innerText.replace(/\u00a0/g, " ").split("\n")
                .map(norm).filter(Boolean).filter(matches);
            return {...common, ...page(s.map(line => line.slice(0, 240)))};
        }
        if (a.section === "table") {
            const grids = all(root, ".x-grid-view").filter(g => !g.querySelector(".x-tree-node-text"));
            const tables = grids.map(g => {
                const panel = g.closest(".x-grid");
                const columns = panel ? all(panel, ".x-column-header-text-inner").map(caption).filter(Boolean) : [];
                const rows = all(g, "tr.x-grid-row").map(r => all(r, "td.x-grid-cell").map(c => norm(c.innerText).slice(0,160)));
                return {columns:columns.slice(0,24), ...page(rows.filter(r=>matches(r.join(" "))).map(r=>r.slice(0,24)))};
            });
            return {...common, tables: tables.slice(-4)};
        }
        return {...common, ...page(controls())};
    }
    if (method === "point") {
        const e = cache.refs.get(a.ref)?.deref();
        if (!e?.isConnected || !shown(e)) throw Error("Элемент изменился. Обновите desktop_view.");
        if (dialog && !dialog.contains(e)) throw Error("Открыт диалог Loginom.");
        if (disabled(e)) throw Error("Элемент недоступен.");
        const at = () => {
            const b = rect(e);
            if (a.x !== undefined && (a.x < 0 || a.y < 0 || a.x >= b.width || a.y >= b.height))
                throw Error("Точка за пределами элемента.");
            return {x:b.x + (a.x ?? b.width/2), y:b.y + (a.y ?? b.height/2)};
        };
        const accessible = p => {
            const hit = document.elementFromPoint(p.x,p.y);
            if (!hit) return false;
            if (hit === e || e.contains(hit) || (e.closest("svg") && hit.parentElement === e.parentElement)) return true;
            // Loginom overlays the hovered icon with a transparent hit rectangle.
            if (e.href?.baseVal?.includes("/vendors/") && hit.tagName === "rect" &&
                hit.ownerSVGElement === e.ownerSVGElement && hit.getAttribute("fill") === "none") {
                const h = rect(hit);
                return Math.abs(h.x+h.width/2-p.x)<2 && Math.abs(h.y+h.height/2-p.y)<2;
            }
            return false;
        };
        let p = at();
        if (!accessible(p) && a.scroll !== false) {
            e.scrollIntoView({block:"center",inline:"center",behavior:"instant"});
            p = at();
        }
        if (!accessible(p)) throw Error("Элемент перекрыт или за пределами видимой области.");
        return p;
    }
    if (method === "field") {
        const e = cache.refs.get(a.ref)?.deref();
        if (!e?.isConnected || !shown(e) || !root.contains(e) || disabled(e) || e.readOnly ||
            !e.matches("textarea,input:not([type=checkbox]):not([type=radio]),[contenteditable=true]"))
            throw Error("Выберите доступное текстовое поле через desktop_view.");
        e.focus();
        if (document.activeElement !== e) throw Error("Не удалось выбрать поле.");
        if (typeof e.select === "function") e.select();
        else document.execCommand("selectAll");
        return true;
    }
    if (method === "node") {
        const found = nodes().filter(n => n.ref === a.node || n.title === norm(a.node));
        if (found.length !== 1) throw Error("Узел должен быть видим на текущем сценарии. Совпадений: " + found.length);
        return found[0];
    }
    if (method === "runButton") {
        const command = e => norm(e.getAttribute("data-qtip")).replace(/\s*\([^)]*\)$/, "");
        const entry = all(root, ".x-toolbar a[data-qtip]").find(e =>
            ["Выполнить узел","Деактивировать узел"].includes(command(e)));
        return entry ? {ref: ref(entry), label: command(entry), disabled: disabled(entry)} : null;
    }
    throw Error("Неизвестный запрос интерфейса.");
}
