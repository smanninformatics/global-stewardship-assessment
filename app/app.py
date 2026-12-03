# G-ASET Multilingual PDF Assessment — deterministic field-name mapping
# Tabs: Assessment | Scores | Action Plan | Trends (multi-assessment time series) | Diagnostics
# Runs fully in-browser (Pyodide / shinylive / GitHub Pages). Pure-Python deps only.
#
# shinylive requirements: pypdf   (langdetect optional)

import re
import io
import csv
import zlib
import html as _html
from datetime import date, datetime, timedelta
from pathlib import Path

from shiny.express import input, render, ui
from shiny import reactive, ui as core_ui
from shiny.session import get_current_session
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

try:
    from pypdf import PdfReader
except ImportError:
    from PyPDF2 import PdfReader

try:
    from langdetect import detect, DetectorFactory
    DetectorFactory.seed = 0
    HAS_LANGDETECT = True
except ImportError:
    HAS_LANGDETECT = False


ui.page_opts(title="Global Antibiotic Stewardship Evaluation Tool: Scoring and Action Plan", fillable=False)

SHOW_DIAGNOSTICS = False   # set True to show the 🔧 Diagnostics tab (AcroForm field map)

# ---------- JS helpers ----------
core_ui.tags.script("""
Shiny.addCustomMessageHandler('update_badges', function(msg) {
    function apply() {
        let missing = false;
        for (const id in msg.items) {
            const el = document.getElementById(id);
            if (el) { el.innerHTML = msg.items[id].html; el.style.background = msg.items[id].bg; }
            else { missing = true; }
        }
        return missing;
    }
    if (apply()) { setTimeout(apply, 150); setTimeout(apply, 500); }
});
""")
core_ui.tags.script("""
Shiny.addCustomMessageHandler('set_form_lock', function(msg) {
    function apply() {
        const c = document.getElementById('dynamic_form_container');
        if (!c) return;
        c.querySelectorAll('input').forEach(el => el.disabled = msg.locked);
        c.style.opacity = msg.locked ? '0.75' : '1';
        c.style.pointerEvents = msg.locked ? 'none' : 'auto';
    }
    apply(); setTimeout(apply, 150); setTimeout(apply, 500);
});
""")

core_ui.tags.style("""
#q_6 .shiny-options-group, #q_35 .shiny-options-group { columns: 2; column-gap: 2rem; }
@media (max-width: 768px) {
    #q_6 .shiny-options-group, #q_35 .shiny-options-group { columns: 1; }
}
""")

core_ui.tags.style("""
#dynamic_form_container .shiny-input-container { width: 100% !important; max-width: 100%; }
#dynamic_form_container .control-label { display: block; }
""")

# ---------- Chart Helpers -------------------

core_ui.tags.style("""
svg.ts-chart .ts-series, svg.ts-chart .ts-legend-item { transition: opacity 0.15s ease; }
svg.ts-chart .ts-series, svg.ts-chart .ts-legend-item, svg.ts-chart .ts-legend-reset { cursor: pointer; }
svg.ts-chart .ts-legend-item:focus, svg.ts-chart .ts-legend-reset:focus { outline: none; }
svg.ts-chart .ts-legend-item:focus rect { stroke: #90caf9; }

/* Selected (click) */
svg.ts-chart.ts-has-active .ts-series:not(.ts-active),
svg.ts-chart.ts-has-active .ts-legend-item:not(.ts-active) { opacity: 0.15; }
svg.ts-chart .ts-series.ts-active .ts-line { stroke-width: 4.5px; stroke-opacity: 1; }
svg.ts-chart .ts-series.ts-active circle { stroke-width: 2.5px; }
svg.ts-chart .ts-legend-item.ts-active text { font-weight: 700; }

/* Hover preview (only when nothing is selected) */
svg.ts-chart.ts-has-hover:not(.ts-has-active) .ts-series:not(.ts-hover),
svg.ts-chart.ts-has-hover:not(.ts-has-active) .ts-legend-item:not(.ts-hover) { opacity: 0.25; }
svg.ts-chart .ts-series.ts-hover .ts-line { stroke-width: 4px; }
""")

core_ui.tags.script("""
(function () {
    window._tsActive = window._tsActive || [];

    function applyChart(svg) {
        const active = new Set(window._tsActive);
        svg.classList.toggle('ts-has-active', active.size > 0);
        svg.querySelectorAll('[data-series]').forEach(el => {
            const on = active.has(el.getAttribute('data-series'));
            el.classList.toggle('ts-active', on);
            // bring highlighted series to the front (SVG paints in DOM order)
            if (on && el.classList.contains('ts-series')) el.parentNode.appendChild(el);
        });
    }
    function applyAll() { document.querySelectorAll('svg.ts-chart').forEach(applyChart); }

    function toggle(key, additive) {
        const set = new Set(window._tsActive);
        if (additive) {
            set.has(key) ? set.delete(key) : set.add(key);
        } else if (set.size === 1 && set.has(key)) {
            set.clear();                       // clicking the only selection clears it
        } else {
            set.clear(); set.add(key);
        }
        window._tsActive = Array.from(set);
        applyAll();
    }

    document.addEventListener('click', function (e) {
        const svg = e.target.closest && e.target.closest('svg.ts-chart');
        if (!svg) return;
        if (e.target.closest('.ts-legend-reset')) { window._tsActive = []; applyAll(); return; }
        const item = e.target.closest('[data-series]');
        if (item) toggle(item.getAttribute('data-series'), e.shiftKey || e.ctrlKey || e.metaKey);
    });

    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && window._tsActive.length) { window._tsActive = []; applyAll(); return; }
        if (e.key !== 'Enter' && e.key !== ' ') return;
        const el = e.target.closest && e.target.closest('svg.ts-chart [data-series], svg.ts-chart .ts-legend-reset');
        if (!el) return;
        e.preventDefault();
        if (el.classList.contains('ts-legend-reset')) { window._tsActive = []; applyAll(); }
        else toggle(el.getAttribute('data-series'), e.shiftKey);
    });

    // Hover preview
    document.addEventListener('mouseover', function (e) {
        const item = e.target.closest && e.target.closest('svg.ts-chart [data-series]');
        if (!item) return;
        const svg = item.closest('svg.ts-chart');
        const key = item.getAttribute('data-series');
        svg.classList.add('ts-has-hover');
        svg.querySelectorAll('[data-series]').forEach(el =>
            el.classList.toggle('ts-hover', el.getAttribute('data-series') === key));
    });
    document.addEventListener('mouseout', function (e) {
        const item = e.target.closest && e.target.closest('svg.ts-chart [data-series]');
        if (!item || (e.relatedTarget && item.contains(e.relatedTarget))) return;
        const svg = item.closest('svg.ts-chart');
        svg.classList.remove('ts-has-hover');
        svg.querySelectorAll('.ts-hover').forEach(el => el.classList.remove('ts-hover'));
    });

    // Re-apply the selection whenever Shiny re-renders the chart
    $(document).on('shiny:value', function (e) {
        if (e.name === 'ts_chart') setTimeout(applyAll, 30);
    });
})();
""")

# ---------- Combined-PDF export (print engine) ----------
core_ui.tags.style("""
#gaset-print-root { display: none; }

@media print {
    body > *:not(#gaset-print-root) { display: none !important; }
    #gaset-print-root { display: block !important; font-size: 10.5pt; color: #000; }
    html, body { background: #fff !important; margin: 0 !important; padding: 0 !important; }

    #gaset-print-root, #gaset-print-root * {
        -webkit-print-color-adjust: exact !important;
        print-color-adjust: exact !important;
        box-shadow: none !important;
    }

    /* One section per tab, each starting on a new page (except the very first) */
    #gaset-print-root > .print-section { break-before: page; }
    #gaset-print-root > .print-section:first-child { break-before: auto; }
    .print-section-title {
        font-size: 1.35em; font-weight: 700; border-bottom: 2px solid #333;
        padding-bottom: 4px; margin: 0 0 10px 0; break-after: avoid;
    }

    /* Flatten bslib layouts so content flows naturally on paper */
    #gaset-print-root .bslib-grid,
    #gaset-print-root .html-fill-container,
    #gaset-print-root .html-fill-item {
        display: block !important; height: auto !important; flex: none !important;
    }
    #gaset-print-root .bslib-grid > * { width: 100% !important; margin-bottom: 8px; }
    #gaset-print-root .card, #gaset-print-root .card-body {
        height: auto !important; max-height: none !important; overflow: visible !important;
        border: 1px solid #bbb !important; margin-bottom: 8px !important;
    }
    #gaset-print-root .card-header {
        background: #e8eef7 !important; font-weight: 700; break-after: avoid;
    }

    /* Hide interactive-only elements */
    #gaset-print-root .btn,
    #gaset-print-root .shiny-download-link,
    #gaset-print-root input[type="file"],
    #gaset-print-root .shiny-input-container:has(input[type="file"]),
    #gaset-print-root .bslib-full-screen-enter,
    #gaset-print-root .nav { display: none !important; }

    #gaset-print-root .shiny-input-container,
    #gaset-print-root tr,
    #gaset-print-root svg { break-inside: avoid; }
    #gaset-print-root table { width: 100% !important; border-collapse: collapse; }
    #gaset-print-root .print-select-value { font-weight: 600; }

    /* Cover page */
    .print-cover { break-after: page; padding-top: 1.5in; }
    .print-cover h1 { font-size: 2em; margin-bottom: 0.4in; border-bottom: 3px solid #1f4e79; }
    .print-cover-table th { text-align: left; padding: 6px 18px 6px 0; width: 30%; color: #333; }
    .print-cover-table td { padding: 6px 0; }
    .print-cover-note { margin-top: 0.6in; font-style: italic; color: #555; }
}
""")

core_ui.tags.script("""
(function () {
    const sleep = ms => new Promise(r => setTimeout(r, ms));

    // Resolve once Shiny has stopped recalculating for ~400 ms (or after maxMs)
    async function waitForShinyIdle(maxMs) {
        const start = Date.now();
        await sleep(250);
        let calm = 0;
        while (Date.now() - start < maxMs) {
            const busy = document.documentElement.classList.contains('shiny-busy');
            calm = busy ? 0 : calm + 100;
            if (calm >= 400) return;
            await sleep(100);
        }
    }

    function linkFor(value) {
        const sel = '.nav-link[data-value="' + CSS.escape(value) + '"]';
        return document.querySelector('#main_tabs ' + sel) || document.querySelector(sel);
    }
    function paneFor(link) {
        const target = link.getAttribute('data-bs-target') || link.getAttribute('href');
        return target ? document.querySelector(target) : null;
    }
    function showTab(link) {
        if (window.bootstrap && bootstrap.Tab) bootstrap.Tab.getOrCreateInstance(link).show();
        else link.click();
    }

    // Replace <select> clones with the selected text (clones lose their selection)
    function freezeSelects(original, clone) {
        const os = original.querySelectorAll('select');
        clone.querySelectorAll('select').forEach((c, i) => {
            const o = os[i];
            const span = document.createElement('span');
            span.className = 'print-select-value';
            span.textContent = o ? Array.from(o.selectedOptions).map(x => x.text).join(', ') : '';
            c.replaceWith(span);
        });
    }

    // Make a clone inert so it can't interfere with the live app
    function sanitize(clone, k, expand) {
        clone.removeAttribute('id');
        clone.querySelectorAll('[id]').forEach(el => el.removeAttribute('id'));
        // Rename radio groups BEFORE insertion, so checked clones don't uncheck the live form
        clone.querySelectorAll('input[type="radio"]').forEach(el => {
            el.name = 'print_' + k + '_' + el.name;
        });
        clone.querySelectorAll('input, textarea, button').forEach(el => { el.disabled = true; });
        clone.querySelectorAll('script').forEach(s => s.remove());
        const shinyClasses = ['shiny-bound-input', 'shiny-bound-output', 'shiny-input-radiogroup',
                              'shiny-input-checkboxgroup', 'shiny-html-output', 'recalculating'];
        [clone, ...clone.querySelectorAll('[class]')].forEach(el => el.classList.remove(...shinyClasses));
        // Undo the form-lock fade
        clone.querySelectorAll('[style*="opacity"]').forEach(el => {
            el.style.opacity = ''; el.style.pointerEvents = '';
        });
        if (expand) clone.querySelectorAll('details').forEach(d => { d.open = true; });
        // Action-plan tiers are main content, not optional detail: always print them open
        clone.querySelectorAll('details.ap-tier').forEach(d => { d.open = true; });
        clone.classList.remove('tab-pane', 'fade');
        clone.style.display = 'block';
    }

    function buildCover(cover) {
        const c = document.createElement('div');
        c.className = 'print-cover';
        const h = document.createElement('h1');
        h.textContent = cover.title;
        c.appendChild(h);
        const tbl = document.createElement('table');
        tbl.className = 'print-cover-table';
        (cover.rows || []).forEach(([k, v]) => {
            const tr = tbl.insertRow();
            const th = document.createElement('th'); th.textContent = k; tr.appendChild(th);
            tr.insertCell().textContent = v;
        });
        c.appendChild(tbl);
        if (cover.note) {
            const p = document.createElement('p');
            p.className = 'print-cover-note';
            p.textContent = cover.note;
            c.appendChild(p);
        }
        return c;
    }

    Shiny.addCustomMessageHandler('gaset_export_pdf', async function (msg) {
        const prevTitle = document.title;
        const active = document.querySelector('.nav-link.active[data-value]');
        const old = document.getElementById('gaset-print-root');
        if (old) old.remove();

        // Page size / orientation for this export
        let pageStyle = document.getElementById('gaset-print-page');
        if (!pageStyle) {
            pageStyle = document.createElement('style');
            pageStyle.id = 'gaset-print-page';
            document.head.appendChild(pageStyle);
        }
        pageStyle.textContent = '@page { size: ' + (msg.paper || 'letter') + ' ' +
                                (msg.orientation || 'portrait') + '; margin: 0.5in; }';

        const root = document.createElement('div');
        root.id = 'gaset-print-root';
        if (msg.cover) root.appendChild(buildCover(msg.cover));

        for (let k = 0; k < msg.tabs.length; k++) {
            const t = msg.tabs[k];
            const link = linkFor(t.value);
            if (!link) continue;
            showTab(link);                       // forces Shiny to render hidden outputs
            await waitForShinyIdle(msg.max_wait_ms || 8000);
            const pane = paneFor(link);
            if (!pane) continue;

            const section = document.createElement('section');
            section.className = 'print-section';
            const h = document.createElement('h2');
            h.className = 'print-section-title';
            h.textContent = t.label;
            section.appendChild(h);

            const clone = pane.cloneNode(true);
            freezeSelects(pane, clone);
            sanitize(clone, k, msg.expand);
            section.appendChild(clone);
            root.appendChild(section);
        }

        if (active) showTab(active);             // restore the user's tab
        document.body.appendChild(root);
        if (msg.filename) document.title = msg.filename;   // default PDF filename

        const cleanup = function () {
            root.remove();
            document.title = prevTitle;
            window.removeEventListener('afterprint', cleanup);
        };
        window.addEventListener('afterprint', cleanup);

        await sleep(300);
        window.print();
    });
})();
""")

# ---------- Custom Action Plan helper -----------

core_ui.tags.style("""
.ap-controls {
    background: #f3f6fb; border: 1px solid #c9d6ea; border-left: 6px solid #2f5597;
    border-radius: 8px; margin: 12px 0 8px 0;
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
.ap-controls > .card-header {
    background: #dfe8f5; color: #1f3864; font-weight: 700; border-bottom: 1px solid #c9d6ea;
}
.ap-controls .card-body { padding-bottom: 4px; }
.ap-controls .control-label, .ap-controls label.form-label { font-weight: 600; color: #1f3864; }
.ap-card:not(.ap-selected) .ap-fields { display: none; }
.ap-card.ap-selected { background: #f5f9ff; }
.ap-card .shiny-input-container:has(input[type="checkbox"]) { margin-bottom: 0; }
details.ap-tier > summary { list-style: none; }
details.ap-tier > summary::-webkit-details-marker { display: none; }
details.ap-tier .ap-chev { display: inline-block; width: 1em; margin-right: 6px; transition: transform .15s; }
details.ap-tier[open] .ap-chev { transform: rotate(90deg); }
.ap-hide-gap details.ap-tier > .ap-card[data-outcome="gap"],
.ap-hide-partial details.ap-tier > .ap-card[data-outcome="partial"] { display: none !important; }
.ap-filter-empty { display: none; }
.ap-filter-empty.ap-show { display: block; }
.ap-only-selected .ap-filter-empty,
.ap-only-selected .ap-card:not(.ap-selected),
.ap-only-selected .ap-tier-empty,
.ap-only-selected .ap-hidden-list,
.ap-only-selected .ap-tier-allmet { display: none !important; }
.print-field-value {
    white-space: pre-wrap; border: 1px solid #ccc; border-radius: 4px;
    padding: 4px 6px; min-height: 1.6em; background: #fff;
}
""")

core_ui.tags.style("""
table.mf-sortable th.mf-sort { cursor: pointer; user-select: none; white-space: nowrap; }
table.mf-sortable th.mf-sort[data-dir="asc"]::after { content: " ▲"; }
table.mf-sortable th.mf-sort[data-dir="desc"]::after { content: " ▼"; }
#gaset-print-root .mf-private { display: none !important; }
""")

core_ui.tags.script("""
document.addEventListener('click', function (e) {
    const th = e.target.closest('table.mf-sortable th.mf-sort');
    if (!th) return;
    const table = th.closest('table'), tbody = table.tBodies[0], col = +th.dataset.col;
    const text = th.dataset.type === 'text';
    const dir = th.dataset.dir === (text ? 'asc' : 'desc') ? (text ? 'desc' : 'asc') : (text ? 'asc' : 'desc');
    table.querySelectorAll('th.mf-sort').forEach(h => delete h.dataset.dir);
    th.dataset.dir = dir;
    const val = tr => tr.cells[col].dataset.v ?? '';
    const rows = Array.from(tbody.rows).sort((a, b) => {
        const x = val(a), y = val(b);
        const c = text ? x.localeCompare(y) : (+x) - (+y);
        return dir === 'asc' ? c : -c;
    });
    rows.forEach(r => tbody.appendChild(r));
});
""")

core_ui.tags.script("""
(function () {
    window._apOnly = false;
    window._apShown = ['gap', 'partial'];   // statuses shown by the status filter
    const openTiers = new Set();          // tiers the user expanded; survives plan re-renders
    document.addEventListener('toggle', function (e) {
        const d = e.target;
        if (!(d instanceof HTMLDetailsElement) || !d.classList.contains('ap-tier')) return;
        if (d.open) openTiers.add(d.dataset.tier); else openTiers.delete(d.dataset.tier);
    }, true);
    function refresh() {
        const root = document.getElementById('action_plan_view');
        if (!root) return;
        root.querySelectorAll('details.ap-tier').forEach(d => {
            if (openTiers.has(d.dataset.tier)) d.open = true;
        });
        root.classList.toggle('ap-only-selected', !!window._apOnly);
        root.classList.toggle('ap-hide-gap', !window._apShown.includes('gap'));
        root.classList.toggle('ap-hide-partial', !window._apShown.includes('partial'));
        root.querySelectorAll('details.ap-tier').forEach(t => {
            const note = t.querySelector(':scope > .ap-filter-empty');
            if (!note) return;
            const visible = Array.from(t.querySelectorAll(':scope > .ap-card'))
                .some(c => window._apShown.includes(c.dataset.outcome));
            note.classList.toggle('ap-show', !visible);
        });
        root.querySelectorAll('.ap-card').forEach(card => {
            const cb = card.querySelector('input[type="checkbox"][id^="ap_sel_"]');
            card.classList.toggle('ap-selected', !!(cb && cb.checked));
        });
        root.querySelectorAll('.ap-tier').forEach(t =>
            t.classList.toggle('ap-tier-empty', !t.querySelector('.ap-card.ap-selected')));
        if (window._apOnly) {
            root.querySelectorAll('details').forEach(d => {
                if (d.querySelector('.ap-card.ap-selected')) d.open = true;
            });
        }
    }
    document.addEventListener('change', function (e) {
        if (e.target && e.target.id && e.target.id.startsWith('ap_sel_')) refresh();
    });
    $(document).on('shiny:value', function (e) {
        if (e.name === 'action_plan_view') setTimeout(refresh, 50);
    });
    Shiny.addCustomMessageHandler('ap_status_filter', function (msg) {
        window._apShown = msg.shown || [];
        refresh();
    });
    Shiny.addCustomMessageHandler('ap_only_selected', function (msg) {
        window._apOnly = !!msg.on;
        refresh();
    });
})();
""")

# ---------- Localization (stems + Yes/Partial/No only) ----------
LANGS = {
    "en": {"name": "English", "yes": r"Yes", "partial": "Partially implemented", "no": "No",
           "domain_kw": r"Domain", "select_all": r"select all that apply",
           "answer_questions": r"Answer questions",
           "footer_re": r"Global Antibiotic Stewardship Evaluation Tool.*?Healthcare Facilities\s*\d+",
           "ui_upload": "Upload G-ASET PDF",
           "ui_desc": "Values are read **deterministically** from the PDF's form fields.",
           "ui_no_pdf": "No PDF uploaded yet.",
           "ui_upload_prompt": "Upload a G-ASET PDF to generate the assessment form.",
           "ui_status": "📄 PDF Status", "ui_scores": "📊 Assessment Scores",
           "ui_domain": "Domain", "ui_score": "Score", "ui_pct": "Percentage", "ui_overall": "OVERALL",
           "ui_scores_later": "Scores will appear after uploading the PDF.",
           "ui_parsed": "✅ Recognized G-ASET form — {nq} scored items (language: {lang}).",
           "ui_unlock_btn": "🔒 Unlock form", "ui_lock_btn": "🔓 Lock form",
           "ui_locked_msg": "🔒 Form is locked (read-only).",
           "ui_unlocked_msg": "🔓 Form is unlocked (editable).",
           "ui_blank": "Not answered"},
    "es": {"name": "Español", "yes": r"S[íi]", "partial": "Parcialmente implementado", "no": "No",
           "domain_kw": r"Secci[oó]n", "select_all": r"[Ss]eleccione todo lo que corresponda",
           "answer_questions": r"Responda las preguntas",
           "footer_re": r"Herramienta global de evaluaci[oó]n.*?internaci[oó]n\s*\d+",
           "ui_upload": "Cargar PDF de G-ASET",
           "ui_desc": "Los valores se leen **directamente** de los campos del PDF.",
           "ui_no_pdf": "No se ha cargado ningún PDF.",
           "ui_upload_prompt": "Cargue un PDF de G-ASET para generar el formulario.",
           "ui_status": "📄 Estado del PDF", "ui_scores": "📊 Puntuaciones",
           "ui_domain": "Sección", "ui_score": "Puntuación", "ui_pct": "Porcentaje", "ui_overall": "TOTAL",
           "ui_scores_later": "Las puntuaciones aparecerán tras cargar el PDF.",
           "ui_parsed": "✅ Formulario G-ASET reconocido — {nq} ítems (idioma: {lang}).",
           "ui_unlock_btn": "🔒 Desbloquear", "ui_lock_btn": "🔓 Bloquear",
           "ui_locked_msg": "🔒 Formulario bloqueado (solo lectura).",
           "ui_unlocked_msg": "🔓 Formulario desbloqueado (editable).",
           "ui_blank": "Sin respuesta"},
    "fr": {"name": "Français", "yes": r"Oui", "partial": "Partiellement mis en œuvre", "no": "Non",
           "domain_kw": r"Domaine",
           "select_all": r"s[ée]lectionnez tout ce qui s'applique|cochez toutes les cases applicables",
           "answer_questions": r"R[ée]pond(?:re|ez) aux questions",
           "footer_re": r"Outil mondial d.?[ée]valuation.*?\s*\d+",
           "ui_upload": "Télécharger le PDF G-ASET",
           "ui_desc": "Les valeurs sont lues **directement** des champs du PDF.",
           "ui_no_pdf": "Aucun PDF téléchargé.",
           "ui_upload_prompt": "Téléchargez un PDF G-ASET pour générer le formulaire.",
           "ui_status": "📄 État du PDF", "ui_scores": "📊 Scores",
           "ui_domain": "Domaine", "ui_score": "Score", "ui_pct": "Pourcentage", "ui_overall": "TOTAL",
           "ui_scores_later": "Les scores apparaîtront après le téléchargement.",
           "ui_parsed": "✅ Formulaire G-ASET reconnu — {nq} items (langue : {lang}).",
           "ui_unlock_btn": "🔒 Déverrouiller", "ui_lock_btn": "🔓 Verrouiller",
           "ui_locked_msg": "🔒 Formulaire verrouillé (lecture seule).",
           "ui_unlocked_msg": "🔓 Formulaire déverrouillé (modifiable).",
           "ui_blank": "Sans réponse"},
    "pt": {"name": "Português", "yes": r"Sim", "partial": "Parcialmente implementado", "no": r"N[ãa]o",
           "domain_kw": r"Dom[íi]nio",
           "select_all": r"selecione todas as op[cç][õo]es aplic[áa]veis|marque todas que se aplicam",
           "answer_questions": r"Responda [àa]s perguntas",
           "footer_re": r"Ferramenta global de avalia[cç][ãa]o.*?\s*\d+",
           "ui_upload": "Carregar PDF do G-ASET",
           "ui_desc": "Os valores são lidos **diretamente** dos campos do PDF.",
           "ui_no_pdf": "Nenhum PDF carregado ainda.",
           "ui_upload_prompt": "Carregue um PDF do G-ASET para gerar o formulário.",
           "ui_status": "📄 Status do PDF", "ui_scores": "📊 Pontuações",
           "ui_domain": "Domínio", "ui_score": "Pontuação", "ui_pct": "Porcentagem", "ui_overall": "TOTAL",
           "ui_scores_later": "As pontuações aparecerão após carregar o PDF.",
           "ui_parsed": "✅ Formulário G-ASET reconhecido — {nq} itens (idioma: {lang}).",
           "ui_unlock_btn": "🔒 Desbloquear", "ui_lock_btn": "🔓 Bloquear",
           "ui_locked_msg": "🔒 Formulário bloqueado (somente leitura).",
           "ui_unlocked_msg": "🔓 Formulário desbloqueado (editável).",
           "ui_blank": "Sem resposta"},
}

# ---------- Canonical schema ----------
_YPN = [1, 2, 3, 5, 7, 8, 10, 12, 13, 15, 16, 17, 20, 21, 22, 23, 24, 25, 26, 27,
        28, 29, 30, 33, 34, 36, 39, 40, 41, 42, 44, 45, 46, 47, 48, 49, 50, 51,
        52, 53, 55, 56, 57, 60, 61, 62, 63, 64, 65, 66]
_CHECKBOX = [4, 9, 11, 14, 18, 19, 31, 32, 37, 38, 43, 54, 58, 59]

CANONICAL = {n: {"type": "ypn"} for n in _YPN}
CANONICAL.update({n: {"type": "checkbox"} for n in _CHECKBOX})
CANONICAL[6] = {"type": "table6"}
CANONICAL[35] = {"type": "table35"}

# ---- Field-name map (from the AcroForm dump) ----
RADIO_FIELDS = {n: f"Assess {n}" for n in _YPN}

CHECKBOX_FIELDS = {
    4:  ["D1_4 Check"] + [f"D1_4 Check{i}" for i in range(2, 17)],
    9:  [f"D1_9 {i}" for i in range(1, 12)],
    11: [f"D1_11 {i}" for i in range(1, 9)],
    14: [f"D2_14 {i}" for i in range(1, 8)],
    18: [f"D2_18 {i}" for i in range(1, 8)],
    19: ["D2_19 1", "D2_19 2", "D2_19 2b", "D2_19 3", "D2_19 4", "D2_19 5", "D2_19 6"],
    31: [f"D4_31 {i}" for i in range(1, 17)],
    32: [f"D4_32 {i}" for i in range(1, 8)],
    37: [f"Assess 37 {i}" for i in range(1, 10)],
    38: [f"Assess 38 {i}" for i in range(1, 6)],
    43: [f"Assess 43 {i}" for i in range(1, 7)],
    54: [f"Assess 54 {i}" for i in range(1, 5)],
    58: [f"Assess 58 {i}" for i in range(1, 14)],
    59: [f"Assess 59 {i}" for i in range(1, 8)],
}
SIX_A_FIELDS = [f"6A {i}" for i in range(1, 14)]
THIRTYFIVE_A_FIELDS = [f"Assess 35A {i}" for i in range(1, 19)]

# ---- Canonical English option labels (display + scoring by index) ----
CHECKBOX_LABELS = {
    4: ["Infection prevention and control (IPC) physician(s)", "IPC nurse(s)", "Non-IPC nurse(s)",
        "Infectious diseases trained physician(s) or clinician(s) with experience practicing infectious diseases",
        "Intensive care unit physician(s)", "Surgeon(s)", "General medicine physician(s)",
        "Other physician(s)",
        "Infectious diseases trained pharmacist(s) or pharmacist(s) with experience practicing infectious diseases",
        "Other clinical pharmacist(s)", "Other staff pharmacist(s)", "Senior healthcare facility leader(s)",
        "Clinical microbiologist(s)", "Information technology specialist(s)", "Not applicable",
        "Other, please specify"],
    9: ["Infection prevention and control", "Infectious diseases", "Patient safety", "Quality",
        "Pharmacy", "Microbiology", "Drug and therapeutics committee", "HIV/tuberculosis (TB) team",
        "Surgery or operating theater", "Not applicable", "Other, please specify"],
    11: ["Infectious diseases trained physician(s) or clinician(s) with experience practicing infectious diseases",
         "Infectious diseases trained pharmacist(s) or pharmacist(s) with experience practicing infectious diseases",
         "Other clinical pharmacist(s)", "Other staff pharmacist(s)",
         "Member(s) of antibiotic stewardship team", "Clinical microbiologist(s)", "Not applicable",
         "Other, please specify"],
    14: ["Infectious diseases trained physician(s) or clinician(s) with experience practicing infectious diseases",
         "Infectious diseases trained pharmacist(s) or pharmacist(s) with experience practicing infectious diseases",
         "Other clinical pharmacist(s)", "Other staff pharmacist(s)", "Clinical microbiologist(s)",
         "Not applicable", "Other, please specify"],
    18: ["Electronic medical record", "List of antibiotics purchased", "List of antibiotics dispensed",
         "Antibiotic administration records", "Syndromic antibiogram", "Cumulative antibiogram",
         "Not applicable"],
    19: ["Antibiotic consumption", "Antibiotic use", "Antibiotic resistance", "Antibiotic cost",
         "Administrative data", "Not applicable", "Other, please specify"],
    31: ["Urinary tract infection", "Community-acquired pneumonia", "Hospital-acquired pneumonia",
         "Ventilator-associated pneumonia", "Sepsis", "Skin and soft tissue infection",
         "Surgical site infection", "Central line-associated bloodstream infection", "Surgical prophylaxis",
         "Intra-abdominal infection", "Febrile neutropenia", "Management of multidrug-resistant organisms",
         "Bacterial meningitis", "Infective endocarditis", "Not applicable", "Other, please specify"],
    32: ["First-line antibiotic agent", "Dose", "Duration", "Alternative antibiotic agents",
         "Antibiotic agents categorized by WHO AWaRe classification", "Not applicable",
         "Other, please specify"],
    37: ["Current antibiotic stewardship resources and activity",
         "Performance against process and outcome indicators for antibiotic use",
         "Antibiotic appropriateness", "Antibiotic resistance", "Key areas of improvement",
         "Areas for further improvement or priority",
         "Areas in which guidance or support from executive and governance units is needed",
         "Not applicable", "Other, please specify"],
    38: ["Healthcare facility management", "Other healthcare facility team members",
         "National authorities (e.g., ministry of health)", "Not applicable", "Other, please specify"],
    43: ["Collect urine and/or respiratory cultures based on appropriate criteria",
         "Initiate discussions about converting from intravenous to oral formulation",
         "Initiate antibiotic \u201ctime outs\u201d", "Antibiotic allergy assessment",
         "Not applicable", "Other, please specify"],
    54: ["Days of therapy", "Defined daily doses", "Not applicable", "Other, please specify"],
    58: ["Antibiotic use or consumption", "Antibiotic appropriateness (agent, dose, duration)",
         "Time to appropriate antibiotic therapy", "Cost-savings", "In-hospital mortality",
         "Length of stay", "Clostridioides difficile infection rates", "Rehospitalization",
         "Antibiotic-related adverse events", "Antibiotic-related near misses", "Antibiotic costs",
         "Not applicable", "Other, please specify"],
    59: ["Antibiotic consumption", "Antibiotic use", "Antibiotic resistance", "Antibiotic cost",
         "Administrative data", "Not applicable", "Other, please specify"],
}
SIX_A_LABELS = ["Not applicable (no antibiotic stewardship team)",
                "Infectious diseases trained physician(s) or clinician(s) with experience practicing infectious diseases",
                "Other physician(s)",
                "Infectious diseases trained pharmacist(s) or pharmacist(s) with experience practicing infectious diseases",
                "Other clinical pharmacist(s)", "Other staff pharmacist(s)",
                "Infection prevention and control (IPC) physician(s)", "IPC Nurse(s)", "Non-IPC Nurse(s)",
                "Clinical microbiologist(s)", "Information technology specialist(s)",
                "Administrative support", "Other(s)"]

THIRTYFIVE_LETTERS = "ABCDEFGHIJKLMNOPQR"
THIRTYFIVE_LABELS = [
    "Antibiotic automatic stops (e.g., 24 hours for surgical prophylaxis)",
    "Antibiotic “time outs” (e.g., review of empiric IV therapy at 48 hours)",
    "Antibiotic reminders: alerts at the time of prescribing tied to a particular antibiotic",
    "Intravenous to oral antibiotic formulation conversion",
    "Prospective audit and feedback of specified antibiotics",
    "Prior authorization of specified antibiotics",
    "Restricted use of antibiotics based on formulary approval for prespecified conditions or populations",
    "Peer comparisons on antibiotic prescribing",
    "In-person antibiotic stewardship clinical rounds",
    "Assessment and clarification of documented antibiotic allergies",
    "Review of outpatient parenteral antibiotic therapy prior to discharge",
    "Alerts to prescribers about potentially duplicative antibiotic coverage",
    "Alerts to prescribers about drug-drug interactions",
    "Dose optimization based on pharmacokinetic and pharmacodynamic parameters",
    "Management of antibiotic shortages/stockouts",
    "Pharmacist- or clinical pharmacologist-assisted dosing in renal or liver dysfunction",
    "Therapeutic drug monitoring of antibiotics with narrow therapeutic index",
    "Awareness campaigns on responsible use of antibiotics",
]

# Checkbox values are stable codes; labels are display-only
ITEM_TEXT_EN = {   # standard English item wording (used when no fillable PDF text is available)
    1: '1. Is antibiotic stewardship identified as a priority by the healthcare facility management/leadership?',
    2: '2. Are antibiotic stewardship activities included in healthcare facility annual plans with key performance indicators?',
    3: '3. Does your healthcare facility have an antibiotic stewardship committee that reviews policies, procedures, treatment guidelines, and operational considerations related to antibiotic stewardship?',
    5: '5. Does the antibiotic stewardship committee meet on a regular basis (minimum quarterly)?',
    7: '7. Does the antibiotic stewardship team meet on a regular basis?',
    8: '8. Does the antibiotic stewardship committee or team have authority to make decisions about policies or procedures related to antibiotic use at your healthcare facility?',
    10: '10. Does the healthcare facility participate in any external networks (e.g., multicenter studies, research or quality improvement collaboratives, data sharing consortiums) related to antibiotic stewardship?',
    12: '12. Is the evidence related to the safety, efficacy, and cost of new antibiotics evaluated before adding to the formulary at your healthcare facility?',
    13: '13. Has the healthcare facility allocated human and financial resources to conduct antibiotic stewardship activities?',
    15: '15. Does the antibiotic stewardship team have an office or physical space to perform antibiotic stewardship activities?',
    16: '16. Does the antibiotic stewardship team have the basic equipment (e.g., telephone, computer) to perform antibiotic stewardship activities?',
    17: '17. Does your healthcare facility have information and decision support systems (tools embedded in the electronic health record to guide clinical decision making) in place to support antibiotic stewardship activities (e.g., review and optimization of antibiotic prescriptions, pre-authorization)?',
    20: '20. Does the antibiotic stewardship team have access to updated evidence in the form of peer-reviewed scientific literature (e.g., published research)?',
    21: '21. Does the healthcare facility have access to laboratory and imaging services (on-site or off-site) that can be used to support antibiotic stewardship interventions?',
    22: '22. Is the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) open 24 hours per day to receive, process, and report microbiologic specimens?',
    23: '23. Is the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) accredited?',
    24: '24. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) have a quality control system?',
    25: '25. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) have an electronic laboratory information system?',
    26: '26. Does the healthcare facility provide training on antibiotic stewardship (e.g., optimizing antibiotic use) in the staff induction training (e.g., new-hire training)?',
    27: '27. Does the healthcare facility offer continuous in-service training or continuous professional development on antibiotic stewardship and IPC to staff?',
    28: '28. Does your healthcare facility provide training on antibiotic stewardship to students or trainees rotating at your healthcare facility?',
    29: '29. Does the healthcare facility provide training for the antibiotic stewardship team on antibiotic stewardship/IPC?',
    30: '30. Does your healthcare facility provide patients and/or families with education about antibiotics?',
    33: '33. Are the guidelines reviewed and updated periodically based on availability of new evidence, with changes communicated to prescribers?',
    34: '34. Does the antibiotic stewardship team use the healthcare facility antibiogram to modify treatment guidelines?',
    36: '36. Are there standardized operating procedures for specific antibiotic stewardship activities (e.g., audit and feedback, guideline development, testing protocols) at your healthcare facility?',
    39: '39. Does the healthcare facility have a formulary/ list of approved antibiotics for use based on the national formulary?',
    40: '40. Does the healthcare facility formulary specify lists of restricted antibiotics that require approval by a designated team or person (pre-authorization)?',
    41: '41. Does the approval of restricted antibiotics take place throughout the workday?',
    42: '42. Does the healthcare facility communicate modifications to the antibiotic formulary to prescribers?',
    44: '44. Does your healthcare facility have a policy that requires prescribers to document antibiotic dose, duration, and indication in the medical record?',
    45: '45. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) utilize rapid diagnostic testing to facilitate early antibiotic adjustments?',
    46: '46. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) have technology to identify the most relevant resistance mechanisms (e.g., extended spectrum beta-lactamases, carbapenemases)?',
    47: '47. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) provide culture and susceptibility results to prescribers in a timely manner (e.g., within 72 hours)?',
    48: '48. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) utilize selective or cascading antibiotic susceptibility testing reporting (e.g., not reporting an antibiotic that would not be appropriate for the source, not reporting a broad-spectrum antibiotic when a narrower spectrum is available)?',
    49: '49. Does the clinical microbiology laboratory used by your healthcare facility (on-site or off-site) put comments in culture results to improve antibiotic prescribing?',
    50: '50. Does the antibiotic stewardship team communicate the emergence of new antibiotic resistance (mechanisms or patterns based on antibiotic susceptibility testing) to prescribers?',
    51: '51. Has the antibiotic stewardship team conducted an analysis of the barriers, challenges, and opportunities for antibiotic stewardship implementation at your healthcare facility?',
    52: '52. Are regular prescription audits, point prevalence surveys to assess the appropriateness of antibiotic prescribing, undertaken at the facility by the antibiotic stewardship committee or relevant team?',
    53: '53. Does the healthcare facility regularly monitor and report the quantity and types of antibiotic use (purchased, prescribed, or dispensed)?',
    55: '55. Does the antibiotic stewardship team develop action plans to address the problems identified related to optimization of antibiotic use (e.g., increase in the consumption of broad-spectrum antibiotics)?',
    56: '56. Does the antibiotic stewardship team monitor compliance with at least one specific antibiotic stewardship activity (e.g., compliance with treatment guidelines) at the healthcare facility?',
    57: '57. Does the antibiotic stewardship committee or team implement strategies (e.g., presentation to healthcare workers on implementation of new infectious disease treatment guidelines) to increase compliance with prioritized antibiotic stewardship activities?',
    60: '60. Does the healthcare facility regularly monitor shortages/ stockouts of essential antibiotics?',
    61: '61. Does your healthcare facility monitor shortages/stockouts of laboratory supplies (e.g., reagents, plates)?',
    62: '62. Is there a mechanism to report concerns about substandard quality of antibiotics (e.g., falsified antibiotics) and diagnostics?',
    63: '63. Does the antibiotic stewardship committee or team regularly monitor and report antibiotic susceptibility and resistance rates for a range of key indicator bacteria?',
    64: '64. Does the antibiotic stewardship team communicate findings from audits/reviews of the quality/appropriateness of antibiotic use to prescribers along with specific action points?',
    65: '65. Does the antibiotic stewardship team report metrics used to assess the impact of antibiotic stewardship activities to healthcare facility management/leadership?',
    66: '66. Does the healthcare facility develop and aggregate an antibiogram and regularly update it?',
    4: '4. Who are the members of the antibiotic stewardship committee at your healthcare facility (select all that apply)?',
    9: '9. Which hospital department(s) or healthcare teams does your antibiotic stewardship committee or team collaborate with (select all that apply)?',
    11: '11. Who is involved in antibiotic formulary/procurement decisions at your healthcare facility (select all that apply)?',
    14: '14. Which of the following are physically present at your healthcare facility (select all that apply)?',
    18: '18. Which of the following can the antibiotic stewardship team access (select all that apply)?',
    19: '19. Which data are available electronically at your healthcare facility (select all that apply)?',
    31: '31. Which of the following treatment guidelines exist at your health-care facility (select all that apply)?',
    32: '32. Which of the following is/are included in treatment guidelines at your healthcare facility (select all that apply)?',
    37: '37. Does the activity report produced by the antibiotic stewardship committee or team include the following (select all that apply)?',
    38: '38. Who is the antibiotic stewardship activity report disseminated to (select all that apply)?',
    43: '43. Do nurses at your healthcare facility do any of the following antibiotic stewardship activities (select all that apply)?',
    54: '54. What metric does the antibiotic stewardship team use to measure antibiotic use or consumption at your healthcare facility (select all that apply)?',
    58: '58. Which of the following metrics are monitored by the antibiotic stewardship team to assess the impact of antibiotic stewardship activities (select all that apply)?',
    59: '59. Which data can be stratified by hospital unit/ward at your healthcare facility (select all that apply)?',
}

SIX_A_CHOICES = {str(i): lab for i, lab in enumerate(SIX_A_LABELS)}
THIRTYFIVE_CHOICES = {l: f"{l}. {lab}" for l, lab in zip(THIRTYFIVE_LETTERS, THIRTYFIVE_LABELS)}

TABLE_ITEM_TEXT = {
    6: "6A. Who are the members of the antibiotic stewardship team at your healthcare "
       "facility (select all that apply)?",
    35: "35A. Which of the following antibiotic stewardship activities are routinely conducted "
        "at your healthcare facility (select all that apply)?",
}
TABLE_ITEM_HINT = {
    6: "Full credit requires an infectious diseases trained physician/clinician, a pharmacist "
       "(ID-trained, clinical, or staff), and a clinical microbiologist. Team details 6B–6E are not scored.",
    35: "Full credit at 9 or more activities; partial credit for 1–8. "
        "Facility-wide implementation (35B) is not scored.",
}

def _as_6a_indices(val):
    out = []
    for x in (val or []):
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out

def _as_35a_letters(val):
    return [x for x in (val or []) if x in THIRTYFIVE_LETTERS]

# ---- Scoring rules (index-based) ----
SCORING = {
    4:  {"rule": "count_range", "full": 8, "partial": 1},
    9:  {"rule": "count", "full": 2, "partial": 1},
    18: {"rule": "count", "full": 2, "partial": 1},
    19: {"rule": "count", "full": 2, "partial": 1},
    31: {"rule": "count_range", "full": 4, "partial": 1},
    37: {"rule": "count", "full": 2, "partial": 1},
    38: {"rule": "count", "full": 2, "partial": 1},
    43: {"rule": "count", "full": 2, "partial": 1},
    54: {"rule": "count_any1"},
    58: {"rule": "count", "full": 2, "partial": 1},
    59: {"rule": "count", "full": 2, "partial": 1},
    32: {"rule": "keywords"},
    11: {"rule": "triad"},
    14: {"rule": "triad"},
}
NA_INDEX = {4: 14, 9: 9, 11: 6, 14: 5, 18: 6, 19: 5, 31: 14, 32: 5,
            37: 7, 38: 3, 43: 4, 54: 2, 58: 11, 59: 5}
TRIAD = {
    6:  {"phys": {1}, "pharm": {3, 4, 5}, "micro": {9}, "na": 0},
    11: {"phys": {0}, "pharm": {1, 2, 3}, "micro": {5}, "na": 6},
    14: {"phys": {0}, "pharm": {1, 2, 3}, "micro": {4}, "na": 5},
}
REQUIRED_IDX = {32: {0, 1, 2, 3}}

DOMAIN_ITEMS = {1: range(1, 13), 2: range(13, 26), 3: range(26, 31),
                4: range(31, 52), 5: range(52, 67)}
DOMAIN_TOTALS = {1: 60, 2: 65, 3: 25, 4: 105, 5: 75}
DOMAIN_TITLES = {
    1: "Domain 1: Leadership Commitment & Accountability",
    2: "Domain 2: Resources",
    3: "Domain 3: Education & Training",
    4: "Domain 4: Antibiotic Stewardship Actions",
    5: "Domain 5: Antibiotic Use Tracking, Monitoring, & Reporting",
}
DOMAIN_SHORT = {1: "D1 Leadership", 2: "D2 Resources", 3: "D3 Education",
                4: "D4 Actions", 5: "D5 Tracking"}
ITEM_DOMAIN = {n: d for d, items in DOMAIN_ITEMS.items() for n in items}
ITEM_FALLBACK = {6: "6. Antibiotic stewardship team composition (6A)",
                 35: "35. Stewardship interventions currently performed (35A)"}
MAX_PER_ITEM = 5.0


# ---------- Action plan engine (four-tier model) ----------
DEFAULT_TIERS = [("core_essential", "Core Essential"), ("core_standard", "Core Standard"),
                 ("enhancement", "Enhancement"), ("advanced_enhancement", "Advanced Enhancement")]
TIER_COLORS = {"core_essential": "#1f3864", "core_standard": "#2f5597",
               "enhancement": "#3a7d44", "advanced_enhancement": "#6a3d9a"}
CONTEXT_LABELS = {"micro": "access to a clinical microbiology laboratory",
                  "ehr": "access to electronic data sources"}
ACT_LETTERS = "ABCDEFGHIJKLMNOPQR"                  # item 35 activities (35A fields 1..18)
ACT_POINTS = MAX_PER_ITEM / len(ACT_LETTERS)         # tier-progress weight per activity
SIX_C_POINTS = MAX_PER_ITEM                          # 6C counted as a 5-point practice
COMP_STATUS = {"met": "✅", "partial": "🟠", "not_met": "🔴", "unknown": "❓"}
SLICE_LABELS = {"4@0-2.5": "Item 4 · at least 1 committee member role",
                "4@2.5-5": "Item 4 · 8 or more committee member roles"}
_TOKEN_RE = re.compile(r"^(\d+)(?:(C)|@([\d.]+)-([\d.]+)|:([A-R]+))?$")
_ACT_LINE = re.compile(r"^\s*[-*]\s*\*\*([A-R])\.\*\*")
BLANK = "blank" 

def _pts(x):
    return f"{round(x, 1):g}"

def _domain_name(d):
    return f"Domain {d}" if d else "Cross-cutting"

def _parse_components(spec):
    comps, bad = [], []
    for tok in [t.strip().upper() for t in spec.split(",") if t.strip()]:
        m = _TOKEN_RE.match(tok)
        if not m:
            bad.append(tok)
            continue
        n = int(m.group(1))
        if m.group(2):
            comps.append({"kind": "flag6c", "item": n, "key": f"{n}C"})
        elif m.group(3):
            lo, hi = float(m.group(3)), float(m.group(4))
            comps.append({"kind": "slice", "item": n, "lo": lo, "hi": hi, "key": f"{n}@{lo:g}-{hi:g}"})
        elif m.group(5):
            acts = sorted(set(m.group(5)))
            comps.append({"kind": "acts", "item": n, "acts": acts, "key": f"{n}:{''.join(acts)}"})
        else:
            comps.append({"kind": "item", "item": n, "key": str(n)})
    return comps, bad

def parse_action_template(text):
    meta = {"version": "", "tiers": list(DEFAULT_TIERS)}
    m = re.search(r"@@meta\s*(.*?)@@endmeta", text, re.DOTALL)
    if m:
        for line in m.group(1).splitlines():
            line = line.strip()
            if line.startswith("version:"):
                meta["version"] = line[8:].strip()
            elif line.startswith("tiers:"):
                tiers = [tuple(s.strip() for s in part.split("=", 1))
                         for part in line[6:].split("|") if "=" in part]
                if tiers:
                    meta["tiers"] = tiers
        text = text[m.end():]
    recs = []
    for part in re.split(r"(?m)^@@rec\s+", text)[1:]:
        header, _, body = part.partition("\n")
        hm = dict(re.findall(r"(\w+)=(\S+)", header))
        body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()
        first, _, rest = body.partition("\n")
        if first.startswith("###"):
            title, text_ = first.lstrip("#").strip(), rest.strip()
        else:
            title, text_ = "(untitled)", body
        comps, bad = _parse_components(hm.get("items", ""))
        recs.append({
            "id": hm.get("id", ""), "tier": hm.get("tier", ""),
            "domain": int(hm["domain"]) if hm.get("domain", "").isdigit() else None,
            "needs": [x for x in hm.get("needs", "").lower().split(",") if x],
            "show_if": hm.get("show_if", ""), "met_if": hm.get("met_if", ""),
            "components": comps, "bad_tokens": bad, "title": title, "text": text_,
        })
    return meta, recs

def _eval_and(expr, env):
    for term in expr.split("&"):
        mm = re.match(r"\s*([\w.]+)\s*(==|!=|<=|>=|<|>)\s*(.+?)\s*$", term)
        if not mm:
            return False
        left, op, rhs = env.get(mm.group(1)), mm.group(2), mm.group(3)
        if left is None:
            return False
        try:
            l, r, num = float(left), float(rhs), True
        except (ValueError, TypeError):
            l, r, num = str(left), str(rhs), False
        ok = {"==": l == r, "!=": l != r,
              "<": num and l < r, "<=": num and l <= r,
              ">": num and l > r, ">=": num and l >= r}[op]
        if not ok:
            return False
    return True

def _eval_condition(expr, env):
    if not expr:
        return True
    return any(_eval_and(alt, env) for alt in expr.split("|"))

def _eval_component(c, per_item, special):
    n = c["item"]
    if c["kind"] == "flag6c":
        v = special.get("6C")
        if v is None:
            return dict(c, earned=0.0, possible=SIX_C_POINTS, status="unknown",
                        label="6C · team leader designated (not answered)")
        return dict(c, earned=SIX_C_POINTS if v else 0.0, possible=SIX_C_POINTS,
                    status="met" if v else "not_met", label="6C · team leader designated")
    if c["kind"] == "acts":
        flags = list(special.get("35A") or [])
        flags += [False] * (len(ACT_LETTERS) - len(flags))
        done = [a for a in c["acts"] if flags[ACT_LETTERS.index(a)]]
        k, tot = len(done), len(c["acts"])
        status = "met" if k == tot else ("partial" if k else "not_met")
        if tot == 1:
            a = c["acts"][0]
            name = THIRTYFIVE_LABELS[ACT_LETTERS.index(a)]
            label = (f"35A · {a}. {name if len(name) <= 70 else name[:69] + '…'} — "
                     + ("routinely conducted" if k else "not routinely conducted"))
        else:
            label = f"35A · activities {', '.join(c['acts'])}: {k} of {tot} routinely conducted"
        return dict(c, earned=k * ACT_POINTS, possible=tot * ACT_POINTS, status=status, done=done,
                    label=label)
    e, p = per_item.get(n, (None, MAX_PER_ITEM))
    e, p = (e or 0.0), (p or MAX_PER_ITEM)
    if c["kind"] == "slice":
        pts = c["hi"] - c["lo"]
        earned = min(max(e - c["lo"], 0.0), pts)
        status = "met" if earned >= pts - 1e-9 else ("partial" if earned > 0 else "not_met")
        return dict(c, earned=earned, possible=pts, status=status,
                    label=SLICE_LABELS.get(c["key"], f"Item {n} (points {c['lo']:g}–{c['hi']:g})"))
    status = "met" if e >= p else ("partial" if e > 0 else "not_met")
    return dict(c, earned=e, possible=p, status=status, label=f"Item {n}")

def evaluate_tiers(per_item, special, ctx, template_text):
    """Score every recommendation, group by tier, and compute tier/domain attainment."""
    meta, recs = parse_action_template(template_text)
    tier_keys = [k for k, _ in meta["tiers"]]
    special = special or {}
    ctx = ctx or {}

    env = {f"item{n}": (0 if e is None else e) for n, (e, _p) in per_item.items()}
    env.update({f"ctx.{k}": v for k, v in ctx.items()})

    problems, seen, evaluated = [], {}, []
    for base in recs:
        r = dict(base)
        r["comps"] = [_eval_component(c, per_item, special) for c in r["components"]]
        if r["domain"] is None:
            r["domain"] = next((ITEM_DOMAIN[c["item"]] for c in r["comps"]
                                if c["item"] in ITEM_DOMAIN), 0)
        r["earned"] = sum(c["earned"] for c in r["comps"])
        r["possible"] = sum(c["possible"] for c in r["comps"])

        # Template consistency checks
        if r["tier"] not in tier_keys:
            problems.append(f"{r['id']}: unknown tier '{r['tier']}'")
        problems += [f"{r['id']}: unrecognized item token '{t}'" for t in r["bad_tokens"]]
        for c in r["comps"]:
            if c["item"] not in CANONICAL:
                problems.append(f"{r['id']}: item {c['item']} is not a G-ASET item")
            keys = [f"35:{a}" for a in c["acts"]] if c["kind"] == "acts" else [c["key"]]
            for k in keys:
                if k in seen:
                    problems.append(f"{k} is assigned to both {seen[k]} and {r['id']}")
                seen[k] = r["id"]

        missing = [k for k in r["needs"] if str(ctx.get(k, "yes")).lower() == "no"]
        if missing:
            r["outcome"] = "hidden"
            r["reason"] = "requires " + " and ".join(CONTEXT_LABELS.get(k, k) for k in missing)
        elif not _eval_condition(r["show_if"], env):
            r["outcome"] = "hidden"
            r["reason"] = f"show_if not satisfied: {r['show_if']}"
        else:
            if r["met_if"]:
                met = _eval_condition(r["met_if"], env)
            else:
                met = bool(r["comps"]) and all(c["status"] == "met" for c in r["comps"])
            if met:
                r["outcome"], r["reason"] = "met", (f"met_if: {r['met_if']}" if r["met_if"]
                                                    else "all linked practices in place")
            elif any(c["earned"] > 0 for c in r["comps"]):
                r["outcome"], r["reason"] = "partial", "some linked practices in place"
            else:
                r["outcome"], r["reason"] = "gap", "linked practices not in place"
        evaluated.append(r)

    # Coverage checks (every item and every 35 activity should be assigned once)
    covered = {c["item"] for r in evaluated for c in r["comps"]}
    uncovered = [n for n in sorted(CANONICAL) if n not in covered]
    if uncovered:
        problems.append("G-ASET items without a recommendation: " + ", ".join(map(str, uncovered)))
    acts_cov = {a for r in evaluated for c in r["comps"] if c["kind"] == "acts" for a in c["acts"]}
    if 35 in covered and len(acts_cov) < len(ACT_LETTERS):
        problems.append("Item 35 activities not assigned: "
                        + ", ".join(a for a in ACT_LETTERS if a not in acts_cov))

    tiers = []
    for key, label in meta["tiers"]:
        trs = [r for r in evaluated if r["tier"] == key]
        vis = [r for r in trs if r["outcome"] != "hidden"]
        # Progress counts completed recommendations only; partial ones do not contribute.
        n_total = len(vis)
        n_met = sum(1 for r in vis if r["outcome"] == "met")
        n_partial = sum(1 for r in vis if r["outcome"] == "partial")

        by_dom = {}                                   # domain -> [complete, total]
        for r in vis:
            acc = by_dom.setdefault(r["domain"], [0, 0])
            acc[1] += 1
            if r["outcome"] == "met":
                acc[0] += 1

        order = lambda r: (r["domain"], r["id"])
        tiers.append({
            "key": key, "label": label,
            "n_total": n_total, "n_met": n_met, "n_partial": n_partial,
            "pct": n_met / n_total * 100 if n_total else 0.0,
            "gaps": sorted([r for r in vis if r["outcome"] != "met"], key=order),
            "met": sorted([r for r in vis if r["outcome"] == "met"], key=order),
            "hidden": sorted([r for r in trs if r["outcome"] == "hidden"], key=order),
            "by_domain": by_dom,
        })
    return {"meta": meta, "tiers": tiers, "recs": evaluated, "problems": problems}

def _rec_body(r):
    """Drop item-35 activities that are already conducted and note them."""
    done = {a for c in r["comps"] if c["kind"] == "acts" for a in c.get("done", [])}
    if not done or r["outcome"] == "met":
        return r["text"]
    kept = []
    for ln in r["text"].splitlines():
        m = _ACT_LINE.match(ln)
        if m and m.group(1) in done:
            continue
        kept.append(ln)
    return "\n".join(kept) + f"\n\n*Already routinely conducted: {', '.join(sorted(done))}.*"

_INLINE_MD = re.compile(r"(\*\*.+?\*\*|\*[^*\s][^*]*?\*)")

def _rgb(hex_color):
    return RGBColor.from_string(hex_color.lstrip("#").upper())

def _docx_runs(par, text, size=None, color=None):
    """Add text to a paragraph, honouring the **bold** / *italic* Markdown used in the template."""
    for part in _INLINE_MD.split(text):
        if not part:
            continue
        if len(part) > 4 and part.startswith("**") and part.endswith("**"):
            run = par.add_run(part[2:-2]); run.bold = True
        elif len(part) > 2 and part.startswith("*") and part.endswith("*"):
            run = par.add_run(part[1:-1]); run.italic = True
        else:
            run = par.add_run(part)
        if size:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = _rgb(color)
    return par

def _docx_md_block(doc, text):
    """Render a recommendation body: paragraphs, '-' bullets, numbered lines, **bold**, *italic*."""
    para = []
    def flush():
        if para:
            _docx_runs(doc.add_paragraph(), " ".join(para))
            para.clear()
    for ln in text.splitlines():
        ln = ln.strip()
        bullet = re.match(r"^[-*]\s+(.*)", ln)
        number = re.match(r"^\d+[.)]\s+(.*)", ln)
        if not ln:
            flush()
        elif bullet:
            flush(); _docx_runs(doc.add_paragraph(style="List Bullet"), bullet.group(1))
        elif number:
            flush(); _docx_runs(doc.add_paragraph(style="List Number"), number.group(1))
        else:
            para.append(ln)
    flush()

def _docx_label(doc, label, value, style=None):
    par = doc.add_paragraph(style=style)
    par.add_run(label).bold = True
    lines = str(value).split("\n")
    for i, line in enumerate(lines):
        run = par.add_run(line)
        if i < len(lines) - 1:
            run.add_break()
    return par

def _docx_table(doc, header, rows, widths_cm=None, font_size=9):
    tbl = doc.add_table(rows=1, cols=len(header))
    tbl.style = "Table Grid"                          # plain borders render in Word, LibreOffice, Google Docs
    hdr = tbl.rows[0]
    tr_pr = hdr._tr.get_or_add_trPr()                 # repeat header row on each page
    rep_hdr = OxmlElement("w:tblHeader"); rep_hdr.set(qn("w:val"), "true"); tr_pr.append(rep_hdr)
    for cell, h in zip(hdr.cells, header):
        shade = OxmlElement("w:shd")
        shade.set(qn("w:val"), "clear"); shade.set(qn("w:color"), "auto"); shade.set(qn("w:fill"), "1F3864")
        cell._tc.get_or_add_tcPr().append(shade)
        run = cell.paragraphs[0].add_run(str(h)); run.bold = True; run.font.size = Pt(font_size)
        run.font.color.rgb = _rgb("#FFFFFF")
    for row in rows:
        for cell, v in zip(tbl.add_row().cells, row):
            run = cell.paragraphs[0].add_run(str(v)); run.font.size = Pt(font_size)
    if widths_cm:
        for row in tbl.rows:
            for cell, w in zip(row.cells, widths_cm):
                cell.width = Cm(w)
    return tbl

def _docx_new(title, subtitle, landscape=False):
    doc = Document()
    sec = doc.sections[0]
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(2))
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    doc.add_heading(title, level=0)
    sub = doc.add_paragraph()
    run = sub.add_run(subtitle); run.italic = True; run.font.color.rgb = _rgb("#555555")
    return doc

def _docx_bytes(doc):
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

def _tier_status(t):
    """Short tier status text shared by the on-screen banner and the Word export."""
    n_not = t["n_total"] - t["n_met"] - t["n_partial"]
    counts = [f"{n_not} not in place" if n_not else "",
              f"{t['n_partial']} partially in place" if t["n_partial"] else ""]
    return " · ".join(c for c in counts if c) or "All recommendations complete"

def build_action_plan_docx(ev, te, tp, facility="", ctx=None):
    ctx = ctx or {}
    yn = lambda k: "Yes" if str(ctx.get(k, "yes")).lower() != "no" else "No"
    overall = te / tp * 100 if tp else 0
    doc = _docx_new(
        "G-ASET Antibiotic Stewardship Action Plan" + (f" — {facility}" if facility else ""),
        f"Generated {date.today().isoformat()}. Draft decision-support output for SME review — "
        f"not a substitute for clinical judgment or local guideline alignment.")

    doc.add_heading("Summary", level=1)
    _docx_label(doc, "Overall G-ASET score: ", f"{te:g} / {tp:g} ({overall:.0f}%)", "List Bullet")
    _docx_label(doc, "Context: ", f"clinical microbiology laboratory access: {yn('micro')} · "
                                  f"electronic data sources: {yn('ehr')}", "List Bullet")
    note = doc.add_paragraph(style="List Bullet")
    note.add_run("Tier progress = completed recommendations ÷ recommendations in the tier; "
                 "partially in place does not count toward progress.").italic = True
    rows = []
    for t in ev["tiers"]:
        doms = []
        for d in DOMAIN_ITEMS:
            done, total = t["by_domain"].get(d, (0, 0))
            doms.append(f"{done / total * 100:.0f}%" if total else "—")
        rows.append([t["label"], f"{t['pct']:.0f}%", f"{t['n_met']}/{t['n_total']}"] + doms)
    _docx_table(doc, ["Tier", "Progress", "Completed"] + [f"D{d}" for d in DOMAIN_ITEMS], rows)

    for t in ev["tiers"]:
        h = doc.add_heading(f"{t['label']} — {t['pct']:.0f}% complete", level=1)
        for run in h.runs:
            run.font.color.rgb = _rgb(TIER_COLORS.get(t["key"], "#37474f"))
        doc.add_paragraph().add_run(_tier_status(t)).bold = True
        if not t["gaps"]:
            doc.add_paragraph().add_run("All recommendations in this tier are complete.").italic = True
        for r in t["gaps"]:
            is_partial = r["outcome"] == "partial"
            doc.add_heading(f"Strengthen: {r['title']}" if is_partial else r["title"], level=2)
            flag = doc.add_paragraph()
            run = flag.add_run(f"{_domain_name(r['domain'])} · "
                               + ("🟠 PARTIALLY IN PLACE" if is_partial else "🔴 NOT IN PLACE"))
            run.bold = True
            run.font.color.rgb = _rgb("#ef6c00" if is_partial else "#c62828")
            _docx_label(doc, "Current status: ", " · ".join(
                f"{COMP_STATUS[c['status']]} {c['label']} "
                f"({_pts(c['earned'])}/{_pts(c['possible'])} pts)" for c in r["comps"]))
            _docx_md_block(doc, _rec_body(r))
        if t["met"]:
            doc.add_heading(f"✅ Already in place ({len(t['met'])})", level=3)
            for r in t["met"]:
                doc.add_paragraph(f"{r['title']} ({_domain_name(r['domain'])})", style="List Bullet")
        if t["hidden"]:
            doc.add_heading(f"🚫 Not applicable in this context ({len(t['hidden'])})", level=3)
            for r in t["hidden"]:
                doc.add_paragraph(f"{r['title']} — {r['reason']}", style="List Bullet")
    return _docx_bytes(doc)

def _custom_plan_rows(ev, store):
    recs = {r["id"]: r for r in ev["recs"]}
    tier_order = {k: i for i, (k, _l) in enumerate(ev["meta"]["tiers"])}
    tier_label = dict(ev["meta"]["tiers"])
    rows = []
    for rid, e in store.items():
        if not e.get("selected") or rid not in recs:
            continue
        r = recs[rid]
        rows.append({"r": r, "tier": tier_label.get(r["tier"], r["tier"]),
                     "owner": (e.get("owner") or "").strip(), "date": e.get("date") or "",
                     "notes": (e.get("notes") or "").strip(),
                     "status": _OUTCOME_STYLE[r["outcome"]][0]})
    rows.sort(key=lambda x: (tier_order.get(x["r"]["tier"], 99), x["r"]["domain"], x["r"]["id"]))
    return rows

def build_custom_plan_docx(ev, store, facility=""):
    rows = _custom_plan_rows(ev, store)
    doc = _docx_new(
        "Customized Antibiotic Stewardship Action Plan" + (f" — {facility}" if facility else ""),
        f"Generated {date.today().isoformat()} from G-ASET results. Draft for facility review and approval.")
    if not rows:
        doc.add_paragraph().add_run("No recommendations selected.").italic = True
        return _docx_bytes(doc)

    doc.add_heading("Plan overview", level=1)
    table_rows = []
    for i, x in enumerate(rows, 1):
        r = x["r"]
        due = x["date"] or "—"
        if _is_overdue(x["date"], r["outcome"]):
            due += " ⚠️ past due"
        table_rows.append([i, r["title"], x["tier"], f"D{r['domain']}", x["status"],
                           x["owner"] or "—", due])
    _docx_table(doc, ["#", "Recommendation", "Tier", "Domain", "Current status",
                      "Accountable owner", "Target date"], table_rows,
                widths_cm=[0.8, 5.2, 2.4, 1.4, 2.4, 2.6, 2.2])

    doc.add_heading("Recommendation details", level=1)
    for i, x in enumerate(rows, 1):
        r = x["r"]
        doc.add_heading(f"{i}. {r['title']}", level=2)
        _docx_label(doc, "Tier / domain: ",
                    f"{x['tier']} · {DOMAIN_TITLES.get(r['domain'], 'Cross-cutting')}", "List Bullet")
        _docx_label(doc, "Current status: ", x["status"], "List Bullet")
        _docx_label(doc, "Accountable owner: ", x["owner"] or "—", "List Bullet")
        _docx_label(doc, "Target date of completion: ", x["date"] or "—", "List Bullet")
        _docx_label(doc, "Implementation notes: ", x["notes"] or "—", "List Bullet")
        doc.add_paragraph().add_run("Recommended action:").bold = True
        _docx_md_block(doc, _rec_body(r))
    return _docx_bytes(doc)

# ---------- Custom action plan state ----------
plan_store = reactive.value({})        # {rec_id: {"selected", "owner", "date", "notes"}}
plan_ui_version = reactive.value(0)    # bump to force the plan to re-render from plan_store
_plan_seen = {}                        # last value seen per input id (prevents stale overwrites)
_EMPTY_ENTRY = {"selected": False, "owner": "", "date": "", "notes": ""}
_PLAN_FIELDS = (("selected", "ap_sel_"), ("owner", "ap_own_"),
                ("date", "ap_date_"), ("notes", "ap_note_"))

def _sid(rec_id):
    """Rec id -> safe input-id suffix (e.g. 'CE-06C' -> 'CE_06C')."""
    return re.sub(r"\W", "_", rec_id)

def _is_overdue(d, outcome):
    try:
        return outcome != "met" and date.fromisoformat(d) < date.today()
    except Exception:
        return False

def _parse_import_date(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return ""

@reactive.effect
def _sync_plan_inputs():
    """Copy changed plan inputs into plan_store (only genuine changes are accepted)."""
    if not parsed_domains.get():
        return
    ev = action_plan_eval()
    with reactive.isolate():
        store = dict(plan_store.get())
    changed = False
    for r in ev["recs"]:
        if r["outcome"] == "hidden":
            continue
        sid = _sid(r["id"])
        entry = dict(store.get(r["id"], _EMPTY_ENTRY))
        for field, prefix in _PLAN_FIELDS:
            key = prefix + sid
            try:
                v = input[key]()
            except Exception:
                continue                       # input not rendered yet
            v = bool(v) if field == "selected" else (v or "")
            if key in _plan_seen and _plan_seen[key] == v:
                continue                       # unchanged since last seen -> ignore
            _plan_seen[key] = v
            if entry.get(field) != v:
                entry[field] = v
                changed = True
        store[r["id"]] = entry
    if changed:
        plan_store.set(store)

@reactive.effect
async def _push_status_filter():
    shown = list(input.ap_status_filter() or [])
    session = get_current_session()
    if session is not None:
        await session.send_custom_message("ap_status_filter", {"shown": shown})

@reactive.effect
async def _push_only_selected():
    on = bool(input.ap_only_selected())
    session = get_current_session()
    if session is not None:
        await session.send_custom_message("ap_only_selected", {"on": on})

@reactive.effect
@reactive.event(input.ap_clear)
def _on_plan_clear():
    plan_store.set({})
    plan_ui_version.set(plan_ui_version.get() + 1)
    core_ui.notification_show("All plan selections cleared.", duration=3)

@reactive.effect
@reactive.event(input.ap_import)
def _on_plan_import():
    f = input.ap_import()
    if not f:
        return
    valid = {r["id"] for r in parse_action_template(ACTION_PLAN_TEMPLATE)[1]}
    try:
        with open(f[0]["datapath"], newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
    except Exception as e:
        core_ui.notification_show(f"Could not read plan file: {e}", type="error", duration=6)
        return
    store, n_ok, unknown = dict(plan_store.get()), 0, []
    for row in rows:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        rid = row.get("rec_id", "")
        if rid not in valid:
            if rid:
                unknown.append(rid)
            continue
        store[rid] = {
            "selected": row.get("selected", "yes").lower() not in ("no", "false", "0"),
            "owner": row.get("accountable_owner", ""),
            "date": _parse_import_date(row.get("target_date", "")),
            "notes": row.get("implementation_notes", ""),
        }
        n_ok += 1
    plan_store.set(store)
    plan_ui_version.set(plan_ui_version.get() + 1)
    msg = f"Loaded {n_ok} plan item(s)."
    if unknown:
        msg += f" Skipped unknown IDs: {', '.join(unknown[:5])}{'…' if len(unknown) > 5 else ''}"
    core_ui.notification_show(msg, type="warning" if unknown else "message", duration=6)

# ---------- Action plan UI helpers ----------
_OUTCOME_STYLE = {"gap": ("🔴 Not in place", "#c62828"), "partial": ("🟠 Partially in place", "#ef6c00"),
                  "met": ("✅ In place", "#2e7d32"), "hidden": ("🚫 Not applicable", "#757575")}
_PRINT_EXACT = "-webkit-print-color-adjust:exact;print-color-adjust:exact;"

def _chip(text, bg, fg="#fff"):
    return core_ui.span(text, style=f"display:inline-block;padding:1px 8px;border-radius:10px;"
                                    f"background:{bg};color:{fg};font-size:0.78em;font-weight:600;"
                                    f"margin-right:6px;{_PRINT_EXACT}")

def _progress(pct, dark=False, height=14):
    pct = max(0.0, min(100.0, pct))
    track = "rgba(255,255,255,0.3)" if dark else "#e9ecef"
    return core_ui.div(
        core_ui.div(
            core_ui.div(style=f"width:{pct:.1f}%;height:100%;background:{band_color(pct)};"
                              f"border-radius:7px;{_PRINT_EXACT}"),
            style=f"flex:1;height:{height}px;background:{track};border-radius:7px;"
                  f"overflow:hidden;{_PRINT_EXACT}"),
        core_ui.span(f"{pct:.0f}%", style=f"min-width:3em;text-align:right;font-weight:700;"
                                          f"color:{'#fff' if dark else '#212121'};"),
        style="display:flex;align-items:center;gap:8px;")

def _tier_banner(t):
    """Tier header, rendered as the clickable <summary> of a collapsible tier."""
    return core_ui.tags.summary(
        core_ui.div(
            core_ui.h4(core_ui.span("▸", class_="ap-chev"), t["label"], style="margin:0;color:#fff;"),
            core_ui.span(_tier_status(t),
                         style="color:#fff;opacity:0.9;font-size:0.9em;"),
            style="display:flex;justify-content:space-between;align-items:baseline;"
                  "flex-wrap:wrap;gap:8px;"),
        style=f"background:{TIER_COLORS.get(t['key'], '#37474f')};padding:12px 16px;"
              f"border-radius:8px;margin:20px 0 10px 0;break-after:avoid;cursor:pointer;{_PRINT_EXACT}")

def _plan_fields(r, entry):
    sid = _sid(r["id"])
    did = f"ap_date_{sid}"
    return core_ui.div(
        core_ui.div(
            core_ui.div(
                core_ui.input_text(f"ap_own_{sid}", "Accountable owner",
                                   value=entry.get("owner", ""), placeholder="Name and/or role",
                                   width="100%"),
                class_="col-md-7"),
            core_ui.div(
                core_ui.tags.label("Target date of completion", for_=did, class_="form-label"),
                core_ui.tags.input(
                    type="date", id=did, value=entry.get("date", ""), class_="form-control",
                    onchange="Shiny.setInputValue(this.id, this.value, {priority: 'event'});"),
                class_="col-md-5 mb-3"),
            class_="row g-2"),
        core_ui.input_text_area(f"ap_note_{sid}", "Implementation notes",
                                value=entry.get("notes", ""), rows=3, width="100%",
                                placeholder="Approach, resources, milestones, barriers…"),
        class_="ap-fields",
        style="border-top:1px dashed #c5d3e3;margin-top:8px;padding-top:8px;")

def _rec_card(r, entry=None):
    label, col = _OUTCOME_STYLE[r["outcome"]]
    title = f"Strengthen: {r['title']}" if r["outcome"] == "partial" else r["title"]
    selectable = entry is not None
    selected = bool(selectable and entry.get("selected"))
    comp_lines = [core_ui.div(f"{COMP_STATUS[c['status']]} {c['label']} "
                              f"({_pts(c['earned'])}/{_pts(c['possible'])} pts)",
                              style="font-size:0.85em;") for c in r["comps"]]
    header = core_ui.div(
        core_ui.div(_chip(_domain_name(r["domain"]), "#455a64"), _chip(label, col)),
        core_ui.input_checkbox(f"ap_sel_{_sid(r['id'])}", "Add to my plan", value=selected)
        if selectable else None,
        style="display:flex;justify-content:space-between;align-items:flex-start;"
              "gap:8px;flex-wrap:wrap;")
    return core_ui.div(
        header,
        core_ui.h5(title, style="margin:6px 0;"),
        core_ui.div(*comp_lines, style="background:#f7f9fb;border-radius:6px;"
                                       "padding:6px 10px;margin-bottom:6px;") if comp_lines else None,
        core_ui.markdown(_rec_body(r)),
        _plan_fields(r, entry) if selectable else None,
        class_="ap-card" + (" ap-selected" if selected else ""),
        style=f"border:1px solid #dde3ea;border-left:5px solid {col};border-radius:6px;"
              f"padding:10px 14px;margin-bottom:10px;break-inside:avoid;{_PRINT_EXACT}",
        **{"data-rec": r["id"], "data-outcome": r["outcome"]})

def _plan_summary(ev, te, tp, ctx):
    overall = te / tp * 100 if tp else 0
    yn = lambda k: "Yes" if str(ctx.get(k, "yes")).lower() != "no" else "No"
    head = [core_ui.tags.th("Tier"), core_ui.tags.th("Progress", style="min-width:180px;"),
            core_ui.tags.th("Completed Recommendations", style="text-align:center;")]
    rows = []
    for t in ev["tiers"]:
        cells = [core_ui.tags.td(core_ui.strong(t["label"])),
                 core_ui.tags.td(_progress(t["pct"])),
                 core_ui.tags.td(f"{t['n_met']} / {t['n_total']}",
                                 style="text-align:center;")]
        rows.append(core_ui.tags.tr(*cells))
    return core_ui.div(
        core_ui.p(core_ui.strong("Overall G-ASET score: "), f"{te:g} / {tp:g} ({overall:.0f}%)",
                  core_ui.tags.br(),
                  core_ui.tags.small(f"Context — microbiology laboratory access: {yn('micro')} · "
                                     f"electronic data sources: {yn('ehr')}", class_="text-muted")),
        core_ui.tags.table(core_ui.tags.thead(core_ui.tags.tr(*head)), core_ui.tags.tbody(*rows),
                           class_="table table-sm table-bordered align-middle"),
        core_ui.tags.small("Progress = % of recommendations within " \
        "                   the tier that have been fully implemented", class_="text-muted"))
# ---------- Language detection ----------
def detect_language(text):
    sample = text[:6000]
    scores = {}
    for code, cfg in LANGS.items():
        s = sum(1 for kw in (cfg["domain_kw"], re.escape(cfg["partial"]), cfg["no"], cfg["yes"])
                if re.search(kw, sample, re.IGNORECASE))
        scores[code] = s
    best = max(scores, key=scores.get)
    if scores[best] >= 3:
        return best
    if HAS_LANGDETECT:
        try:
            code = detect(sample)
            if code in LANGS:
                return code
        except Exception:
            pass
    return best if scores[best] >= 2 else "en"

# ---------- Reading form values by field name ----------
def _decode_radio(v):
    if v is None:
        return None
    s = str(v).lstrip("/").strip()
    return {"0": "yes", "1": "partial", "2": "no"}.get(s)

def _cb_on(v):
    if v is None:
        return False
    return str(v).lstrip("/").strip().lower() not in ("", "off", "none")

def _is_35a_yes(v):
    return v is not None and str(v).lstrip("/").strip() == "0"

def _read_6c(fields):
    """True if any 6C (team leader) answer is Yes; None if no 6C fields exist.
    VERIFY field names/values in the Diagnostics field map."""
    names = [n for n in fields if re.match(r"^\s*6\s*C\b", str(n), re.IGNORECASE)]
    if not names:
        return None
    for n in names:
        v = fields[n].get("/V")
        if v is None:
            continue
        s = str(v).lstrip("/").strip().lower()
        if s in ("0", "yes", "y", "on", "true"):
            return True
    return False

def read_by_schema(reader):
    fields = reader.get_fields() or {}

    def fv(name):
        f = fields.get(name)
        return f.get("/V") if f else None

    options, defaults, special = {}, {}, {}
    for n, fld in RADIO_FIELDS.items():
        defaults[n] = _decode_radio(fv(fld))
    for n, flds in CHECKBOX_FIELDS.items():
        labels = CHECKBOX_LABELS[n]
        options[n] = labels
        defaults[n] = [labels[i] for i, fn in enumerate(flds) if _cb_on(fv(fn))]

    six_a = [i for i, fn in enumerate(SIX_A_FIELDS) if _cb_on(fv(fn))]
    flags35 = [_is_35a_yes(fv(fn)) for fn in THIRTYFIVE_A_FIELDS]   # A..R in order

    # Form defaults (editable questions)
    defaults[6] = six_a
    defaults[35] = [l for l, on in zip(THIRTYFIVE_LETTERS, flags35) if on]

    # PDF-original values (kept for reference / items not in the form, e.g. 6C)
    special[6] = six_a
    special["35A"] = flags35
    special[35] = sum(flags35)
    special["6C"] = _read_6c(fields)
    return options, defaults, special

FLATTENED_HELP = (
    "This PDF has no fillable form fields. It looks like a printed or flattened copy (e.g. saved "
    "with Print → Save as PDF), so its answers are only drawn on the page and can't be read. "
    "Ask for the original file saved with the Download/Save button in Chrome or Edge, or with "
    "Save in Adobe Acrobat/Reader (not Print).")

def unrecognized_reason(reader, blank_hint=False):
    """Why a PDF can't be scored, in words a facility can act on."""
    try:
        n = len(reader.get_fields() or {})
    except Exception:
        n = 0
    if n == 0:
        return FLATTENED_HELP + (" Or use “📝 Start a blank assessment” to enter the answers by hand."
                                 if blank_hint else "")
    return (f"Not the standard G-ASET fillable form ({n} form fields found, but not the expected "
            "names).")

def schema_applies(reader):
    try:
        names = set((reader.get_fields() or {}).keys())
    except Exception:
        return False
    return "Assess 1" in names and "D1_4 Check" in names

# ---------- Scoring (index-based) ----------
def _ypn(val):
    return 5.0 if val == "yes" else (2.5 if val == "partial" else 0.0)

def _score_checkbox(num, selected_labels):
    labels = CHECKBOX_LABELS[num]
    idxs = set()
    for l in (selected_labels or []):
        try:
            idxs.add(labels.index(l))
        except ValueError:
            pass
    na = NA_INDEX.get(num)
    real = len([i for i in idxs if i != na])
    rule = SCORING.get(num, {})
    r = rule.get("rule")
    if r in ("count", "count_range"):
        return 5.0 if real >= rule["full"] else (2.5 if real >= rule["partial"] else 0.0)
    if r == "count_any1":
        return 5.0 if real >= 1 else 0.0
    if r == "triad":
        spec = TRIAD[num]
        ok = all(any(i in idxs for i in spec[g]) for g in ("phys", "pharm", "micro"))
        return 5.0 if ok else (2.5 if real >= 1 else 0.0)
    if r == "keywords":
        return 5.0 if REQUIRED_IDX[num].issubset(idxs) else (2.5 if real >= 1 else 0.0)
    return 0.0

def _score_6(indices):
    spec = TRIAD[6]
    idxs = set(indices or [])
    ok = all(any(i in idxs for i in spec[g]) for g in ("phys", "pharm", "micro"))
    real = len([i for i in idxs if i != spec["na"]])
    return 5.0 if ok else (2.5 if real >= 1 else 0.0)

def score_item(num, val):
    t = CANONICAL[num]["type"]
    if t == "ypn":
        return (_ypn(val), MAX_PER_ITEM)
    if t == "table6":
        return (_score_6(val or []), MAX_PER_ITEM)
    if t == "table35":
        n = int(val or 0)
        return (5.0 if n >= 9 else (2.5 if n >= 1 else 0.0), MAX_PER_ITEM)
    return (_score_checkbox(num, val or []), MAX_PER_ITEM)

def score_values(values, special):
    """Score every canonical item. 6 and 35 come from the form when present,
    otherwise from the PDF-derived special data."""
    per = {}
    for num in CANONICAL:
        if num == 6:
            raw = values.get(6)
            val = _as_6a_indices(raw) if raw is not None else special.get(6, [])
        elif num == 35:
            raw = values.get(35)
            val = len(_as_35a_letters(raw)) if raw is not None else special.get(35, 0)
        else:
            val = values.get(num)
        per[num] = score_item(num, val)
    return per

def aggregate_scores(per):
    """Roll per-item scores up into domain rows + overall totals."""
    domains, te, tp = [], 0.0, 0.0
    for dnum, items in DOMAIN_ITEMS.items():
        de = sum((per.get(n, (None, 0))[0] or 0.0) for n in items)
        dp = DOMAIN_TOTALS[dnum]
        domains.append((dnum, DOMAIN_TITLES[dnum], de, dp))
        te += de; tp += dp
    return domains, te, tp

def score_color(earned, possible):
    if earned is None or not possible:
        return "#9e9e9e"
    ratio = earned / possible
    return "#2e7d32" if ratio >= 0.99 else ("#ef6c00" if ratio >= 0.49 else "#c62828")

# ---------- Question stems (localized display text) ----------
KEEP_SELECT_ALL = True   # True: "...access (select all that apply)?"  False: "...access?"

def _ws_tolerant(pattern):
    """Allow any whitespace (incl. line breaks) wherever the pattern has a space."""
    return pattern.replace(" ", r"\s+")

def parse_stems_all(text, cfg):
    if "footer_re" in cfg:
        text = re.sub(cfg["footer_re"], "\n", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"[ \t]+", " ", text)

    item_re = re.compile(r"(?:^|\n)\s*(\d{1,3})\.\s+(.+?)(?=(?:\n\s*\d{1,3}\.\s)|\Z)", re.DOTALL)
    sel = _ws_tolerant(cfg["select_all"])
    ans = _ws_tolerant(cfg["answer_questions"])
    yes, partial = cfg["yes"], _ws_tolerant(re.escape(cfg["partial"]).replace(r"\ ", " "))

    # Whole parenthetical, e.g. "(select all that apply)?" or "select all that apply:"
    sel_block = re.compile(rf"\(?\s*(?:{sel})\s*\)?\s*[?:]?", re.IGNORECASE)

    out = {}
    for m in item_re.finditer(text):
        num = int(m.group(1))
        if not (1 <= num <= 66) or num in out:
            continue
        raw = m.group(2).strip()
        if len(raw) < 8:
            continue

        # Candidate cut points (earliest wins)
        cuts = []
        m_sel = sel_block.search(raw)
        if m_sel:
            cuts.append(("sel", m_sel.end() if KEEP_SELECT_ALL else m_sel.start()))
        for pat in (ans, rf"{yes}\s+{partial}", rf"\n\s*{yes}\b"):
            mm = re.search(pat, raw, re.IGNORECASE)
            if mm:
                cuts.append(("other", mm.start()))
        kind, cut = min(cuts, key=lambda c: c[1]) if cuts else ("none", len(raw))

        stem = re.sub(r"\s+", " ", raw[:cut]).strip()
        if kind == "sel" and not KEEP_SELECT_ALL:
            stem = stem.rstrip(" (:") + "?"

        # Safety net: drop an unclosed trailing "(…" fragment, tidy punctuation
        stem = re.sub(r"\s*\([^)]*$", "", stem).rstrip(" :")
        if stem and stem[-1] not in "?.:)":
            stem += "?"

        if len(stem) >= 5:
            out[num] = f"{num}. {stem}"
    return out

# ---------- Field dump (diagnostic) ----------
def dump_fields(reader):
    rows = []
    try:
        fields = reader.get_fields() or {}
    except Exception:
        fields = {}
    for name, f in fields.items():
        rows.append({"name": str(name), "type": str(f.get("/FT")),
                     "value": str(f.get("/V")), "states": str(f.get("/_States_"))})
    return rows

# =====================================================================
# ---------- Time-series helpers (Trends tab) ----------
# =====================================================================
TREND_STABLE_PP = 2.0     # |slope| below this (pp/year) is reported as "stable"
#TARGET_PCT = 80.0         # "green" threshold used for projections
SERIES_COLORS = {1: "#0072B2", 2: "#E69F00", 3: "#009E73", 4: "#CC79A7",
                 5: "#56B4E9", "overall": "#000000"}   # Okabe-Ito (color-blind safe)

_DATE_PATTERNS = [
    (re.compile(r"(20\d{2})[-_.](0[1-9]|1[0-2])[-_.](0[1-9]|[12]\d|3[01])"), True),
    (re.compile(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), True),
    (re.compile(r"(20\d{2})[-_.](0[1-9]|1[0-2])(?![-_.]?\d)"), False),
]

def date_from_filename(name):
    for pat, has_day in _DATE_PATTERNS:
        m = pat.search(name)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)),
                            int(m.group(3)) if has_day else 1)
            except ValueError:
                continue
    return None

def date_from_pdf_metadata(reader):
    """Use the PDF's /ModDate (when the filled form was last saved)."""
    try:
        meta = reader.metadata or {}
        raw = str(meta.get("/ModDate") or "")
        m = re.search(r"(\d{4})(\d{2})(\d{2})", raw)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except Exception:
        pass
    return None

def parse_scores_csv(path):
    """Read a gaset_scores.csv exported from the Scores tab (item-level section)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    if not rows or [c.strip().lower() for c in rows[0][:3]] != ["item", "earned", "possible"]:
        raise ValueError("Not a G-ASET scores export (expected header 'Item, Earned, Possible').")
    per = {}
    for row in rows[1:]:
        if not row or not row[0].strip():
            break
        try:
            num = int(row[0])
        except ValueError:
            break
        if num not in CANONICAL:
            continue
        e = float(row[1]) if len(row) > 1 and row[1].strip() else None
        p = float(row[2]) if len(row) > 2 and row[2].strip() else MAX_PER_ITEM
        per[num] = (e, p)
    for num in CANONICAL:
        per.setdefault(num, (None, MAX_PER_ITEM))
    return per

def slope_per_year(dates, ys):
    """Ordinary least-squares slope in percentage points per year."""
    if len(dates) < 2:
        return None
    t0 = min(dates)
    xs = [(d - t0).days / 365.25 for d in dates]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx

def trend_direction(slope):
    if slope is None:
        return "—"
    if slope > TREND_STABLE_PP:
        return "▲ Improving"
    if slope < -TREND_STABLE_PP:
        return "▼ Declining"
    return "► Stable"

#def project_target_date(last_date, last_pct, slope, target=TARGET_PCT):
#    if last_pct > target:
#        return "Reached"
#    if slope is None:
#        return "—"
#    if slope <= 0:
#        return "Not on track"
#    years = (target - last_pct) / slope
#    if years > 10:
#        return "> 10 years"
#    return (last_date + timedelta(days=round(years * 365.25))).isoformat()

#def trend_summary(pts):
#    dates = [p["date"] for p in pts]
#    rows = []
#    for k in list(DOMAIN_ITEMS) + ["overall"]:
#        ys = [p["overall"] if k == "overall" else p["dpct"][k] for p in pts]
#        slope = slope_per_year(dates, ys)
#        rows.append({
#            "key": k,
#            "name": "OVERALL" if k == "overall" else DOMAIN_TITLES[k],
#            "baseline": ys[0], "latest": ys[-1],
#            "d_base": ys[-1] - ys[0],
#            "d_prev": (ys[-1] - ys[-2]) if len(ys) > 1 else None,
#            "slope": slope, "direction": trend_direction(slope),
#            "projection": project_target_date(dates[-1], ys[-1], slope),
#        })
#   return rows

def trend_summary(pts):
    dates = [p["date"] for p in pts]
    rows = []
    for k in list(DOMAIN_ITEMS) + ["overall"]:
        ys = [p["overall"] if k == "overall" else p["dpct"][k] for p in pts]
        slope = slope_per_year(dates, ys)
        rows.append({
            "key": k,
            "name": "OVERALL" if k == "overall" else DOMAIN_TITLES[k],
            "baseline": ys[0], "latest": ys[-1],
            "d_base": ys[-1] - ys[0],
            "d_prev": (ys[-1] - ys[-2]) if len(ys) > 1 else None,
            "slope": slope, "direction": trend_direction(slope),
        })
    return rows

def item_changes(prev, last):
    up, down = [], []
    for n in sorted(CANONICAL):
        a = prev["per"].get(n, (None, 0))[0] or 0.0
        b = last["per"].get(n, (None, 0))[0] or 0.0
        if b > a:
            up.append((n, a, b))
        elif b < a:
            down.append((n, a, b))
    return up, down

def band_color(pct):
    """≤50% red · 51–80% yellow · >80% green."""
    if pct > 80:
        return "#2e7d32"
    if pct > 50:
        return "#f9a825"
    return "#c62828"

def band_text_color(pct):
    return "#212121" if 50 < pct <= 80 else "#ffffff"

# =====================================================================
# ---------- Multi-facility comparison helpers ----------
# =====================================================================
_FAC_NOISE = re.compile(r"(?i)\b(g\s?aset|assessment|form|final|draft|v\d+)\b")

def guess_facility_name(filename):
    """Best-effort facility name from a filename (dates and boilerplate words removed)."""
    stem = Path(filename).stem
    for pat, _full in _DATE_PATTERNS:
        stem = pat.sub(" ", stem)
    stem = _FAC_NOISE.sub(" ", re.sub(r"[_\-]+", " ", stem))
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    return stem or Path(filename).stem

def _fac_key(name):
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()

def _fac_sid(key):
    """Stable input-id suffix for a facility key."""
    return f"{zlib.crc32(key.encode('utf-8')):08x}"

def anon_label(i):
    """0 -> 'Facility A', 25 -> 'Facility Z', 26 -> 'Facility AA'."""
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return f"Facility {s}"

def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2

def evaluate_with_coverage(per, special, ctx, template_text, full=True):
    """evaluate_tiers, but recommendations that need PDF-only details (35A activities, 6C)
    are marked 'unknown' when the scores came from a CSV."""
    ev = evaluate_tiers(per, special, ctx, template_text)
    if not full:
        for r in ev["recs"]:
            if any(c["kind"] in ("acts", "flag6c") for c in r["comps"]):
                r["outcome"] = "unknown"
    return ev

def compile_facilities(records, names, ctxs, template_text):
    """Group uploads by facility name, combine partial PDFs, and score each facility.
    records: uploaded files; names: {uid: facility name}; ctxs: {facility key: context}."""
    groups = {}
    for r in records:
        if not r["ok"]:
            continue
        nm = (names.get(r["uid"]) or "").strip() or r["facility"]
        groups.setdefault(_fac_key(nm), {"name": nm, "files": []})["files"].append(r)

    tier_keys = [k for k, _l in parse_action_template(template_text)[0]["tiers"]]
    facs = []
    for key, g in groups.items():
        pdfs = [f for f in g["files"] if f["kind"] == "pdf"]
        notes = []
        if pdfs:
            m = merge_pdf_answers(pdfs, {})
            per, special, full = score_values(m["defaults"], m["special"]), m["special"], True
            if m["conflicts"]:
                notes.append(f"{len(m['conflicts'])} item(s) answered differently across files — "
                             "newest file used")
            if len(pdfs) < len(g["files"]):
                notes.append("score CSV(s) ignored — PDFs take priority")
        else:
            per, special, full = dict(g["files"][-1]["per"]), {}, False
            if len(g["files"]) > 1:
                notes.append("several score CSVs — newest used")
        ctx = ctxs.get(key) or {"micro": "yes", "ehr": "yes"}
        ev = evaluate_with_coverage(per, special, ctx, template_text, full)
        outcomes = {r["id"]: r["outcome"] for r in ev["recs"]}
        rec_tier = {r["id"]: r["tier"] for r in ev["recs"]}
        t1 = [o for rid, o in outcomes.items()
              if tier_keys and rec_tier[rid] == tier_keys[0] and o in ("met", "partial", "gap")]
        doms, te, tp = aggregate_scores(per)
        facs.append({
            "key": key, "name": g["name"], "files": [f["name"] for f in g["files"]],
            "full": full, "notes": notes, "per": per, "ctx": ctx, "recs": ev["recs"],
            "answers": m["defaults"] if pdfs else None,
            "date": max((f["date"] for f in g["files"] if f.get("date")), default=None),
            "overall": te / tp * 100 if tp else 0.0,
            "dpct": {dn: (de / dp * 100 if dp else 0.0) for dn, _n, de, dp in doms},
            "tier1": (sum(o == "met" for o in t1) / len(t1) * 100) if t1 else None,
            "outcomes": outcomes,
        })
    rec_meta = {r["id"]: r for r in (ev["recs"] if facs else [])}
    return {"facilities": facs, "rec_meta": rec_meta,
            "tiers": parse_action_template(template_text)[0]["tiers"]}

ANALYSIS_COLUMNS = ["source", "assessment_id", "facility", "assessment_date", "n_files",
                    "micro_lab_access", "electronic_data_access", "record_type",
                    "domain", "domain_name", "item", "item_text", "answer",
                    "rec_id", "recommendation", "tier", "outcome", "earned", "possible", "pct"]
_OUTCOME_TEXT = {"met": "In place", "partial": "Partially in place", "gap": "Not in place",
                 "hidden": "Not applicable", "unknown": "Not assessable from CSV"}

def _answer_cell(num, answers):
    if answers is None:
        return ""                                     # scores-only source (CSV)
    val = answers.get(num)
    return "Not answered" if _norm_answer(num, val) is None else _answer_text(num, val)

def analysis_rows(a, tier_labels, stems):
    """Tidy rows for one assessment: overall, domains, items and recommendations.
    a: {source, assessment_id, facility, date, n_files, ctx, per, answers, recs}"""
    yn = lambda k: "" if a.get("ctx") is None else ("No" if a["ctx"].get(k) == "no" else "Yes")
    base = {"source": a["source"], "assessment_id": a["assessment_id"], "facility": a["facility"],
            "assessment_date": a["date"].isoformat() if a.get("date") else "",
            "n_files": a.get("n_files", ""), "micro_lab_access": yn("micro"),
            "electronic_data_access": yn("ehr")}
    pct = lambda e, p: f"{e / p * 100:.1f}" if p else ""
    domains, te, tp = aggregate_scores(a["per"])
    rows = [dict(base, record_type="overall", earned=f"{te:g}", possible=f"{tp:g}", pct=pct(te, tp))]
    for dn, name, de, dp in domains:
        rows.append(dict(base, record_type="domain", domain=dn, domain_name=name,
                         earned=f"{de:g}", possible=f"{dp:g}", pct=pct(de, dp)))
    item_dom = {n: d for d, items in DOMAIN_ITEMS.items() for n in items}
    for n in sorted(a["per"]):
        e, p = a["per"][n]
        rows.append(dict(base, record_type="item", domain=item_dom.get(n, ""),
                         domain_name=DOMAIN_TITLES.get(item_dom.get(n), ""), item=n,
                         item_text=TABLE_ITEM_TEXT.get(n) if n in (6, 35) else stems.get(n, ""),
                         answer=_answer_cell(n, a.get("answers")),
                         earned="" if e is None else f"{e:g}", possible=f"{p:g}",
                         pct="" if e is None else pct(e, p)))
    for r in a.get("recs") or []:
        e = sum(c["earned"] for c in r["comps"]); p = sum(c["possible"] for c in r["comps"])
        rows.append(dict(base, record_type="recommendation", domain=r["domain"] or "",
                         domain_name=DOMAIN_TITLES.get(r["domain"], "Cross-cutting"),
                         rec_id=r["id"], recommendation=r["title"],
                         tier=tier_labels.get(r["tier"], r["tier"]),
                         outcome=_OUTCOME_TEXT.get(r["outcome"], r["outcome"]),
                         earned=f"{e:g}", possible=f"{p:g}", pct=pct(e, p)))
    return rows

def network_gaps(comp):
    """Per recommendation: how many facilities have it not in place / partial / in place."""
    tier_order = {k: i for i, (k, _l) in enumerate(comp["tiers"])}
    rows = []
    for rid, r in comp["rec_meta"].items():
        cnt = {"gap": 0, "partial": 0, "met": 0}
        for f in comp["facilities"]:
            o = f["outcomes"].get(rid)
            if o in cnt:
                cnt[o] += 1
        n = sum(cnt.values())
        if not n:
            continue
        rows.append({"id": rid, "title": r["title"], "tier": r["tier"], "domain": r["domain"],
                     "n": n, **cnt, "pct_open": (cnt["gap"] + cnt["partial"]) / n * 100})
    rows.sort(key=lambda x: (-x["pct_open"], -x["gap"], tier_order.get(x["tier"], 99), x["id"]))
    return rows



def svg_trend_chart(pts, show_domains=True, width=900, height=420):
    """Dependency-free SVG line chart of domain/overall % over time (click-to-highlight)."""
    esc = _html.escape
    L, R, T, B = 55, 185, 20, 80
    pw, ph = width - L - R, height - T - B
    dates = [p["date"] for p in pts]
    d0, d1 = min(dates), max(dates)
    span = (d1 - d0).days

    def X(d):
        return L + pw / 2 if span == 0 else L + (d - d0).days / span * pw

    def Y(v):
        return T + ph * (1 - max(0.0, min(100.0, v)) / 100)

    s = [f'<svg class="ts-chart" viewBox="0 0 {width} {height}" width="100%" '
         f'xmlns="http://www.w3.org/2000/svg" '
         f'style="max-width:{width}px;font-family:system-ui,-apple-system,Segoe UI,sans-serif;'
         f'font-size:12px;" role="img" aria-label="G-ASET score trends over time">']

    # Traffic-light bands, gridlines, thresholds, axes
    for lo, hi, col in ((0, 50, "#c62828"), (50, 80, "#f9a825"), (80, 100, "#2e7d32")):
        s.append(f'<rect x="{L}" y="{Y(hi):.1f}" width="{pw}" height="{Y(lo) - Y(hi):.1f}" '
                 f'fill="{col}" fill-opacity="0.08"/>')
    for v in range(0, 101, 20):
        y = Y(v)
        s.append(f'<line x1="{L}" y1="{y:.1f}" x2="{L + pw}" y2="{y:.1f}" stroke="#e0e0e0"/>')
        s.append(f'<text x="{L - 8}" y="{y + 4:.1f}" text-anchor="end" fill="#555">{v}%</text>')
    for v in (50, 80):
        s.append(f'<line x1="{L}" y1="{Y(v):.1f}" x2="{L + pw}" y2="{Y(v):.1f}" '
                 f'stroke="#888" stroke-dasharray="4 3"/>')
    s.append(f'<line x1="{L}" y1="{T}" x2="{L}" y2="{T + ph}" stroke="#555"/>')
    s.append(f'<line x1="{L}" y1="{T + ph}" x2="{L + pw}" y2="{T + ph}" stroke="#555"/>')
    s.append(f'<text x="14" y="{T + ph / 2:.1f}" text-anchor="middle" fill="#333" '
             f'transform="rotate(-90 14 {T + ph / 2:.1f})">Score (%)</text>')

    # X ticks
    uniq = sorted(set(dates))
    rotate = len(uniq) > 5
    for d in uniq:
        x = X(d)
        s.append(f'<line x1="{x:.1f}" y1="{T + ph}" x2="{x:.1f}" y2="{T + ph + 5}" stroke="#555"/>')
        if rotate:
            ty = T + ph + 18
            s.append(f'<text x="{x:.1f}" y="{ty}" text-anchor="end" fill="#333" '
                     f'transform="rotate(-35 {x:.1f} {ty})">{d.isoformat()}</text>')
        else:
            s.append(f'<text x="{x:.1f}" y="{T + ph + 20}" text-anchor="middle" fill="#333">'
                     f'{d.isoformat()}</text>')
    s.append(f'<text x="{L + pw / 2:.1f}" y="{height - 8}" text-anchor="middle" fill="#333">'
             f'Assessment date</text>')

    # Series (each wrapped in a clickable group)
    keys = (list(DOMAIN_ITEMS) if show_domains else []) + ["overall"]
    for k in keys:
        is_o = k == "overall"
        col = SERIES_COLORS[k]
        name = "Overall" if is_o else DOMAIN_SHORT[k]
        xy = [(X(p["date"]), Y(p["overall"] if is_o else p["dpct"][k]),
               p["overall"] if is_o else p["dpct"][k], p) for p in pts]
        s.append(f'<g class="ts-series" data-series="{k}">')
        if len(xy) > 1:
            path = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in xy)
            # wide invisible hit area so thin lines are easy to click/hover
            s.append(f'<polyline class="ts-hit" points="{path}" fill="none" '
                     f'stroke="transparent" stroke-width="14"/>')
            s.append(f'<polyline class="ts-line" points="{path}" fill="none" stroke="{col}" '
                     f'stroke-width="{3.5 if is_o else 2}" stroke-opacity="{1 if is_o else 0.85}"/>')
        for x, y, v, p in xy:
            tip = esc(f"{name}\n{p['date'].isoformat()} — {p['label']}\n{v:.1f}%")
            s.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{5 if is_o else 4}" fill="{col}" '
                     f'stroke="white" stroke-width="1.5"><title>{tip}</title></circle>')
        s.append('</g>')

    # Clickable legend
    lx, ly = L + pw + 20, T + 10
    for i, k in enumerate(keys):
        name = "Overall" if k == "overall" else DOMAIN_SHORT[k]
        y = ly + i * 22
        s.append(f'<g class="ts-legend-item" data-series="{k}" role="button" tabindex="0" '
                 f'aria-label="Highlight {esc(name)}">'
                 f'<rect x="{lx - 4}" y="{y - 10}" width="{R - 24}" height="20" rx="4" '
                 f'fill="transparent"/>'
                 f'<line x1="{lx}" y1="{y}" x2="{lx + 22}" y2="{y}" stroke="{SERIES_COLORS[k]}" '
                 f'stroke-width="{3.5 if k == "overall" else 2}"/>'
                 f'<circle cx="{lx + 11}" cy="{y}" r="4" fill="{SERIES_COLORS[k]}"/>'
                 f'<text x="{lx + 30}" y="{y + 4}" fill="#222">{esc(name)}</text></g>')
    ry = ly + len(keys) * 22 + 6
    s.append(f'<g class="ts-legend-reset" role="button" tabindex="0" aria-label="Show all series">'
             f'<rect x="{lx - 4}" y="{ry - 10}" width="{R - 24}" height="20" rx="4" fill="transparent"/>'
             f'<text x="{lx}" y="{ry + 4}" fill="#1565c0" text-decoration="underline">↺ Show all</text></g>')
    s.append(f'<text x="{lx}" y="{ry + 26}" fill="#888" font-size="10.5">Click to highlight;</text>')
    s.append(f'<text x="{lx}" y="{ry + 40}" fill="#888" font-size="10.5">Shift/Ctrl-click to compare</text>')
    s.append("</svg>")
    return "".join(s)

def _item_label(n, stems, max_len=110):
    txt = stems.get(n) or ITEM_FALLBACK.get(n, f"Item {n}")
    return txt if len(txt) <= max_len else txt[:max_len - 1] + "…"

def _delta_span(v):
    if v is None:
        return "—"
    col = "#2e7d32" if v > 0.05 else ("#c62828" if v < -0.05 else "#555")
    return core_ui.span(f"{v:+.1f} pp", style=f"color:{col};font-weight:600;")

def _pct_cell(pct, title=""):
    return core_ui.tags.td(
        f"{pct:.0f}%", title=title,
        style=(f"background:{band_color(pct)};color:{band_text_color(pct)};text-align:center;"
               f"font-weight:600;-webkit-print-color-adjust:exact;print-color-adjust:exact;"))

def _truncate(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"

def svg_domain_bar_chart(domains, te, tp, overall_label="OVERALL", width=900):
    """Horizontal bar chart of domain % with traffic-light colors (dependency-free SVG)."""
    esc = _html.escape
    rows = [(f"D{d} · {name.split(': ', 1)[-1]}", de, dp, False) for d, name, de, dp in domains]
    rows.append((overall_label, te, tp, True))

    L, R, T, BH, GAP, EXTRA = 330, 120, 16, 26, 12, 14
    pw = width - L - R
    ys, y = [], T
    for row in rows:
        if row[3]:                 # extra space before the OVERALL bar
            y += EXTRA
        ys.append(y)
        y += BH + GAP
    plot_top, plot_bottom = T - 6, y - GAP + 6
    height = plot_bottom + 64

    def X(v):
        return L + max(0.0, min(100.0, v)) / 100 * pw

    s = [f'<svg viewBox="0 0 {width} {height}" width="100%" xmlns="http://www.w3.org/2000/svg" '
         f'style="max-width:{width}px;font-family:system-ui,-apple-system,Segoe UI,sans-serif;'
         f'font-size:12px;" role="img" aria-label="G-ASET domain scores">']

    # Traffic-light bands
    for lo, hi, col in ((0, 50, "#c62828"), (50, 80, "#f9a825"), (80, 100, "#2e7d32")):
        s.append(f'<rect x="{X(lo):.1f}" y="{plot_top}" width="{X(hi) - X(lo):.1f}" '
                 f'height="{plot_bottom - plot_top}" fill="{col}" fill-opacity="0.07"/>')
    # Gridlines + x labels
    for v in range(0, 101, 20):
        x = X(v)
        s.append(f'<line x1="{x:.1f}" y1="{plot_top}" x2="{x:.1f}" y2="{plot_bottom}" stroke="#e0e0e0"/>')
        s.append(f'<text x="{x:.1f}" y="{plot_bottom + 16}" text-anchor="middle" fill="#555">{v}%</text>')
    for v in (50, 80):
        s.append(f'<line x1="{X(v):.1f}" y1="{plot_top}" x2="{X(v):.1f}" y2="{plot_bottom}" '
                 f'stroke="#888" stroke-dasharray="4 3"/>')
    # Separator above OVERALL
    sep_y = ys[-1] - (EXTRA + GAP) / 2
    s.append(f'<line x1="10" y1="{sep_y:.1f}" x2="{width - 10}" y2="{sep_y:.1f}" stroke="#bbb"/>')

    for (label, e, p, is_overall), y in zip(rows, ys):
        pct = e / p * 100 if p else 0.0
        tip = esc(f"{label}: {e:g} / {p:g} points ({pct:.1f}%)")
        weight = 700 if is_overall else 400
        stroke, sw = ("#000", 1.5) if is_overall else ("#333", 0.5)
        s.append(f'<text x="{L - 10}" y="{y + BH / 2 + 4:.1f}" text-anchor="end" fill="#222" '
                 f'font-weight="{weight}">{esc(_truncate(label, 48))}<title>{tip}</title></text>')
        s.append(f'<rect x="{L}" y="{y}" width="{max(X(pct) - L, 1.5):.1f}" height="{BH}" rx="3" '
                 f'fill="{band_color(pct)}" stroke="{stroke}" stroke-width="{sw}">'
                 f'<title>{tip}</title></rect>')
        s.append(f'<text x="{X(pct) + 6:.1f}" y="{y + BH / 2 + 4:.1f}" fill="#222" '
                 f'font-weight="{weight}">{pct:.0f}%  ({e:g}/{p:g})</text>')

    s.append(f'<text x="{L + pw / 2:.1f}" y="{plot_bottom + 34}" text-anchor="middle" '
             f'fill="#333">Score (%)</text>')
    # Legend
    lx, ly = L, plot_bottom + 54
    for i, (col, lab) in enumerate((("#c62828", "≤ 50%"), ("#f9a825", "51–80%"), ("#2e7d32", "> 80%"))):
        x = lx + i * 110
        s.append(f'<rect x="{x}" y="{ly - 10}" width="14" height="14" rx="2" fill="{col}"/>')
        s.append(f'<text x="{x + 20}" y="{ly + 1}" fill="#333">{lab}</text>')
    s.append("</svg>")
    return "".join(s)

# ---------- Action plan template ----------
try:
    APP_DIR = Path(__file__).resolve().parent
except NameError:
    APP_DIR = Path.cwd()

TEMPLATE_PATH = APP_DIR / "ga_action_plan.md"

_FALLBACK_TEMPLATE = """@@meta
tiers: foundational 0-40 | developing 40-70 | advanced 70-100
domain_priority: 1 2 4 5 3
@@endmeta

@@rec id=FALLBACK domain=0 when=short priority=high
### Template file not found
- `ga_action_plan.md` was not bundled with the app. Add it to the app folder.
"""

def load_action_template():
    try:
        return TEMPLATE_PATH.read_text(encoding="utf-8")
    except Exception:
        return _FALLBACK_TEMPLATE

ACTION_PLAN_TEMPLATE = load_action_template()

# =====================================================================
# ---------- Reactive state ----------
# =====================================================================
parsed_domains = reactive.value([])
pdf_meta = reactive.value(None)
current_lang = reactive.value("en")
geo_defaults = reactive.value({})
pdf_special = reactive.value({})
field_dump = reactive.value([])
form_locked = reactive.value(True)
reset_counter = reactive.value(0)
item_stems = reactive.value({})          # {item_num: localized stem} from the sidebar PDF
pdf_files = reactive.value([])           # every PDF uploaded in the sidebar (compiled together)
conflict_choices = reactive.value({})    # {item_num: uid of the file whose answer the user picked}
_pdf_uid = {"n": 0}

ts_records = reactive.value([])          # assessments uploaded on the Trends tab
_ts_uid = {"n": 0}                       # per-session id counter for date inputs
mf_records = reactive.value([])          # files uploaded on the Facilities tab
_mf_uid = {"n": 0}

def _norm_answer(num, val):
    """Comparable form of one item's answer; None means unanswered.
    An empty checkbox selection can't be told apart from 'skipped', so it counts as unanswered."""
    if CANONICAL[num]["type"] == "ypn":
        return val if val in ("yes", "partial", "no") else None
    val = [str(v) for v in (val or [])]
    return tuple(sorted(val)) if val else None

def _answer_text(num, val):
    """Human-readable answer for the conflict panel."""
    if CANONICAL[num]["type"] == "ypn":
        return {"yes": "Yes", "partial": "Partial", "no": "No"}.get(val, "Not answered")
    if num == 6:
        return "; ".join(SIX_A_LABELS[int(i)] for i in val if 0 <= int(i) < len(SIX_A_LABELS))
    if num == 35:
        return "Activities " + ", ".join(sorted(val))
    return "; ".join(val)

def _read_pdf_file(fi):
    """Read one sidebar upload. Field values are language-independent, so they are read once."""
    _pdf_uid["n"] += 1
    rec = {"uid": _pdf_uid["n"], "name": fi["name"], "size": fi.get("size", 0), "pages": 0,
           "text": "", "fields": [], "recognized": False, "error": "",
           "defaults": {}, "special": {}, "n_answered": 0}
    try:
        reader = PdfReader(fi["datapath"])
        rec["pages"] = len(reader.pages)
        rec["text"] = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        rec["fields"] = dump_fields(reader)
        if schema_applies(reader):
            _opts, defaults, special = read_by_schema(reader)
            rec.update(recognized=True, defaults=defaults, special=special,
                       n_answered=sum(1 for n in CANONICAL
                                      if _norm_answer(n, defaults.get(n)) is not None))
        else:
            rec["reason"] = unrecognized_reason(reader, blank_hint=True)
    except Exception as e:
        rec["error"] = f"Could not read file: {e}"
    return rec

def merge_pdf_answers(files, choices):
    """Compile answers from several recognized G-ASET PDFs into one assessment.
    Where files disagree, the user's pick wins; until they pick, the newest upload is used."""
    good = [f for f in files if f["recognized"]]
    defaults, sources, conflicts = {}, {}, {}
    for num in CANONICAL:
        answered = [(f, _norm_answer(num, f["defaults"].get(num))) for f in good]
        answered = [(f, a) for f, a in answered if a is not None]
        if not answered:
            defaults[num] = None if CANONICAL[num]["type"] == "ypn" else []
            sources[num] = []
            continue
        distinct = {a for _f, a in answered}
        src = answered[-1][0]                                  # newest upload
        if len(distinct) > 1:
            uids = [f["uid"] for f, _a in answered]
            pick = choices.get(num)
            resolved = pick in uids
            if resolved:
                src = next(f for f, _a in answered if f["uid"] == pick)
            conflicts[num] = {"options": [(f["uid"], f["name"], f["defaults"][num]) for f, _a in answered],
                              "pick": src["uid"], "resolved": resolved}
        chosen = _norm_answer(num, src["defaults"].get(num))
        val = src["defaults"].get(num)
        defaults[num] = list(val) if isinstance(val, list) else val
        sources[num] = [f["uid"] for f, a in answered if a == chosen]

    letters35 = set(defaults.get(35) or [])
    six_c = [f["special"].get("6C") for f in good]
    special = {
        6: list(defaults.get(6) or []),
        "35A": [l in letters35 for l in THIRTYFIVE_LETTERS],
        35: len(letters35),
        # 6C has no separate "No" answer in the PDF, so any file reporting a leader counts
        "6C": True if True in six_c else (False if False in six_c else None),
    }
    n_blank = sum(1 for n in RADIO_FIELDS if defaults.get(n) is None)
    return {"defaults": defaults, "special": special, "sources": sources,
            "conflicts": conflicts, "n_blank": n_blank, "good": good}

@reactive.calc
def pdf_merge():
    return merge_pdf_answers(pdf_files.get(), conflict_choices.get())

def _rebuild_assessment(lang_choice):
    """Rebuild the Assessment form from every uploaded PDF."""
    files = pdf_files.get()
    try:
        field_dump.set([dict(r, file=f["name"]) for f in files for r in f["fields"]])
        if not files:
            pdf_meta.set(None); parsed_domains.set([])
            geo_defaults.set({}); pdf_special.set({}); item_stems.set({})
            return
        with reactive.isolate():
            merged = merge_pdf_answers(files, conflict_choices.get())
        good = merged["good"]
        base = good[0] if good else files[0]
        if lang_choice and lang_choice != "auto":
            lang = lang_choice
        else:
            lang = detect_language(base["text"]) if base["text"].strip() else "en"
        current_lang.set(lang)
        cfg = LANGS[lang]
        if not good:
            parsed_domains.set([]); geo_defaults.set({}); pdf_special.set({})
            pdf_meta.set({"name": files[0]["name"], "lang": cfg["name"], "recognized": False})
            return

        geo_defaults.set(merged["defaults"])
        pdf_special.set(merged["special"])
        stems = parse_stems_all(base["text"], cfg) if base["text"].strip() else {}
        stems = {**ITEM_TEXT_EN, **stems}         # PDF wording wins; built-in English fills gaps
        item_stems.set(stems)
        radio_choices = {
            "yes": next((c for c in ["Sí", "Si", "Yes", "Oui", "Sim"]
                         if re.fullmatch(cfg["yes"], c, re.IGNORECASE)), "Yes"),
            "partial": cfg["partial"],
            "no": cfg["no"],
            BLANK: f" {cfg.get('ui_blank', 'Not answered')}",
        }
        domains, nq = [], 0
        for dnum, items in DOMAIN_ITEMS.items():
            qs = []
            for num in items:
                meta = CANONICAL[num]
                if num == 6:
                    qs.append({"id": "q_6", "number": 6, "type": "checkbox",
                               "text": TABLE_ITEM_TEXT[6], "hint": TABLE_ITEM_HINT[6],
                               "options": SIX_A_CHOICES})
                    qs.append({"id": "q_6c", "number": "6C", "type": "radio6c",
                               "text": '6C. Is anyone on the antibiotic stewardship team designated as an antibiotic stewardship team leader?',
                               "options": {"yes": radio_choices["yes"], "no": cfg["no"],
                                           BLANK: radio_choices[BLANK]}})
                elif num == 35:
                    qs.append({"id": "q_35", "number": 35, "type": "checkbox",
                               "text": TABLE_ITEM_TEXT[35], "hint": TABLE_ITEM_HINT[35],
                               "options": THIRTYFIVE_CHOICES})
                elif meta["type"] == "ypn":
                    qs.append({"id": f"q_{num}", "number": num, "text": stems.get(num, f"{num}."),
                               "type": "radio", "options": radio_choices})
                else:
                    qs.append({"id": f"q_{num}", "number": num, "text": stems.get(num, f"{num}."),
                               "type": "checkbox", "options": CHECKBOX_LABELS[num]})
                nq += 1
            domains.append({"num": dnum, "name": DOMAIN_TITLES[dnum], "questions": qs})
        parsed_domains.set(domains)
        pdf_meta.set({"name": good[0]["name"] if len(good) == 1
                              else f"Compiled assessment ({len(good)} PDFs)",
                      "files": [f["name"] for f in good], "lang": cfg["name"], "recognized": True,
                      "n_questions": nq, "n_blank": merged["n_blank"]})
    except Exception as e:
        import traceback
        pdf_meta.set({"error": f"{e}\n{traceback.format_exc()}"})
        parsed_domains.set([]); geo_defaults.set({}); pdf_special.set({})

def _blank_record():
    """A file-less record so an assessment can be entered by hand."""
    _pdf_uid["n"] += 1
    return {"uid": _pdf_uid["n"], "name": "Manual entry (blank form)", "size": 0, "pages": 0,
            "text": "", "fields": [], "recognized": True, "error": "", "manual": True,
            "defaults": {n: (None if CANONICAL[n]["type"] == "ypn" else []) for n in CANONICAL},
            "special": {"6C": None}, "n_answered": 0}

def _push_form_value(num, val):
    """Set one Assessment input to a (merged) PDF value without re-rendering the form."""
    if CANONICAL[num]["type"] == "ypn":
        core_ui.update_radio_buttons(f"q_{num}", selected=val if val else BLANK)
    else:
        core_ui.update_checkbox_group(f"q_{num}", selected=[str(v) for v in (val or [])])

def _load_trend_file(fi):
    """Score one uploaded file (PDF or scores CSV) for the Trends tab."""
    _ts_uid["n"] += 1
    rec = {"uid": _ts_uid["n"], "name": fi["name"], "size": fi.get("size", 0),
           "ok": False, "error": "", "date": None, "date_source": "", "per": {}, "overall": 0.0}
    try:
        reader = None
        if fi["name"].lower().endswith(".csv"):
            per = parse_scores_csv(fi["datapath"])
        else:
            reader = PdfReader(fi["datapath"])
            if not schema_applies(reader):
                rec["error"] = unrecognized_reason(reader)
                return rec
            _opts, defaults, special = read_by_schema(reader)
            per = score_values(defaults, special)
            rec.update(answers=defaults, special=special)

        d, src = date_from_filename(fi["name"]), "filename"
        if d is None and reader is not None:
            d, src = date_from_pdf_metadata(reader), "PDF modified date — please verify"
        _doms, te, tp = aggregate_scores(per)
        rec.update({"ok": True, "per": per, "date": d, "date_source": src if d else "",
                    "overall": te / tp * 100 if tp else 0.0})
    except Exception as e:
        rec["error"] = f"Could not read file: {e}"
    return rec

def _load_facility_file(fi):
    """Read one upload for the Facilities tab (keeps answers so partial PDFs can be combined)."""
    _mf_uid["n"] += 1
    is_csv = fi["name"].lower().endswith(".csv")
    rec = {"uid": _mf_uid["n"], "name": fi["name"], "size": fi.get("size", 0),
           "kind": "csv" if is_csv else "pdf", "ok": False, "recognized": False, "error": "",
           "facility": guess_facility_name(fi["name"]), "date": date_from_filename(fi["name"]),
           "defaults": {}, "special": {}, "per": {}}
    try:
        if is_csv:
            rec["per"] = parse_scores_csv(fi["datapath"])
        else:
            reader = PdfReader(fi["datapath"])
            if not schema_applies(reader):
                rec["error"] = unrecognized_reason(reader)
                return rec
            _opts, defaults, special = read_by_schema(reader)
            rec.update(defaults=defaults, special=special, recognized=True,
                       per=score_values(defaults, special))
        rec["ok"] = True
    except Exception as e:
        rec["error"] = f"Could not read file: {e}"
    return rec

# ---------- Event handlers ----------
@reactive.effect
@reactive.event(input.pdf_file)
def _on_upload():
    new = input.pdf_file() or []
    files = list(pdf_files.get())
    seen = {(f["name"], f["size"]) for f in files}
    added = False
    for fi in new:
        if (fi["name"], fi.get("size", 0)) in seen:
            continue
        files.append(_read_pdf_file(fi))
        added = True
    if added:
        pdf_files.set(files)
        _rebuild_assessment(_lang_choice())

def _lang_choice():
    try:
        return input.lang_override()
    except Exception:
        return "auto"

@reactive.effect
@reactive.event(input.lang_override)
def _on_lang_change():
    if pdf_files.get():
        _rebuild_assessment(_lang_choice())

@reactive.effect
@reactive.event(input.pdf_remove)
def _on_pdf_remove():
    uid = input.pdf_remove()
    pdf_files.set([f for f in pdf_files.get() if f["uid"] != uid])
    conflict_choices.set({n: u for n, u in conflict_choices.get().items() if u != uid})
    _rebuild_assessment(_lang_choice())

@reactive.effect
@reactive.event(input.start_blank)
def _on_start_blank():
    files = list(pdf_files.get())
    if any(f.get("manual") for f in files):
        core_ui.notification_show("A blank assessment is already open on the Assessment tab.",
                                  type="message", duration=4)
        return
    files.append(_blank_record())
    pdf_files.set(files)
    _rebuild_assessment(_lang_choice())
    form_locked.set(False)                    # answers are typed in, so open the form for editing

@reactive.effect
@reactive.event(input.pdf_clear)
def _on_pdf_clear():
    pdf_files.set([])
    conflict_choices.set({})
    _rebuild_assessment(_lang_choice())

@reactive.effect
@reactive.event(input.conf_pick)
def _on_conflict_pick():
    msg = input.conf_pick() or {}
    num, uid = int(msg["num"]), int(msg["uid"])
    choices = dict(conflict_choices.get())
    choices[num] = uid
    conflict_choices.set(choices)
    merged = merge_pdf_answers(pdf_files.get(), choices)
    geo_defaults.set(merged["defaults"])
    pdf_special.set(merged["special"])
    _push_form_value(num, merged["defaults"][num])

@reactive.effect
@reactive.event(input.toggle_lock)
def _on_toggle_lock():
    form_locked.set(not form_locked.get())

@reactive.effect
@reactive.event(input.reset_form)
def _on_reset():
    reset_counter.set(reset_counter.get() + 1)

@reactive.effect
def _update_lock_button_label():
    cfg = LANGS[current_lang.get()]
    core_ui.update_action_button(
        "toggle_lock", label=cfg["ui_unlock_btn"] if form_locked.get() else cfg["ui_lock_btn"])

@reactive.effect
async def _push_lock_state():
    locked = form_locked.get()
    _ = parsed_domains.get(); _ = reset_counter.get()
    session = get_current_session()
    if session is not None:
        await session.send_custom_message("set_form_lock", {"locked": locked})

@reactive.effect
@reactive.event(input.ts_files)
def _on_ts_upload():
    files = input.ts_files() or []
    existing = list(ts_records.get())
    seen = {(r["name"], r["size"]) for r in existing}
    for fi in files:
        if (fi["name"], fi.get("size", 0)) in seen:
            continue
        existing.append(_load_trend_file(fi))
    ts_records.set(existing)

@reactive.effect
@reactive.event(input.ts_clear)
def _on_ts_clear():
    ts_records.set([])

@reactive.effect
@reactive.event(input.ts_remove)
def _on_ts_remove():
    uid = input.ts_remove()
    ts_records.set([r for r in ts_records.get() if r["uid"] != uid])

@reactive.effect
@reactive.event(input.mf_files)
def _on_mf_upload():
    existing = list(mf_records.get())
    seen = {(r["name"], r["size"]) for r in existing}
    for fi in input.mf_files() or []:
        if (fi["name"], fi.get("size", 0)) not in seen:
            existing.append(_load_facility_file(fi))
    mf_records.set(existing)

@reactive.effect
@reactive.event(input.mf_clear)
def _on_mf_clear():
    mf_records.set([])

@reactive.effect
@reactive.event(input.mf_remove)
def _on_mf_remove():
    uid = input.mf_remove()
    mf_records.set([r for r in mf_records.get() if r["uid"] != uid])

# ---------- Report Export Reactive ----------


EXPORT_TABS = [("assessment", "📝 Assessment"), ("scores", "📊 Scores"),
               ("action_plan", "🧭 Action Plan"), ("trends", "📈 Trends"),
               ("facilities", "🏥 Facilities")]
if SHOW_DIAGNOSTICS:
    EXPORT_TABS.append(("diagnostics", "🔧 Diagnostics"))
export_prefs = reactive.value({"tabs": ["assessment", "scores", "action_plan", "trends"],
                               "cover": True, "expand": False, "orientation": "portrait"})

@reactive.effect
@reactive.event(input.export_pdf)
def _open_export_modal():
    prefs = export_prefs.get()
    core_ui.modal_show(core_ui.modal(
        core_ui.p("Select the tabs to combine into one PDF (exported in tab order):"),
        core_ui.input_checkbox_group("export_tabs", None, choices=dict(EXPORT_TABS),
                                     selected=prefs["tabs"]),
        core_ui.input_checkbox("export_cover", "Include cover page", prefs["cover"]),
        core_ui.input_checkbox("export_expand",
                               "Expand collapsed sections (rule trace, field map)", prefs["expand"]),
        core_ui.input_radio_buttons("export_orientation", "Orientation",
                                    {"portrait": "Portrait", "landscape": "Landscape"},
                                    selected=prefs["orientation"], inline=True),
        core_ui.tags.small("In the print dialog choose “Save as PDF” and enable "
                           "“Background graphics” to keep score colors.", class_="text-muted"),
        title="📄 Export to PDF", easy_close=True, size="m",
        footer=core_ui.TagList(
            core_ui.modal_button("Cancel"),
            core_ui.input_action_button("export_go", "📄 Create PDF", class_="btn-success"))))

@reactive.effect
@reactive.event(input.export_go)
async def _do_export():
    chosen = list(input.export_tabs() or [])
    if not chosen:
        core_ui.notification_show("Select at least one tab to export.", type="warning", duration=4)
        return
    export_prefs.set({"tabs": chosen, "cover": input.export_cover(),
                      "expand": input.export_expand(), "orientation": input.export_orientation()})
    core_ui.modal_remove()

    labels = dict(EXPORT_TABS)
    meta = pdf_meta.get() or {}
    facility = (input.ctx_facility() or "").strip()
    stamp = date.today().isoformat()

    overall = "—"
    if parsed_domains.get():
        _per, _domains, te, tp = all_scores()
        if tp:
            overall = f"{te:g} / {tp:g} ({te / tp * 100:.0f}%)"

    safe_fac = re.sub(r"[^A-Za-z0-9_-]+", "_", facility).strip("_")
    filename = "_".join(x for x in ["GASET_Report", safe_fac, stamp] if x)

    cover = None
    if input.export_cover():
        cover = {
            "title": "G-ASET Antibiotic Stewardship Assessment Report",
            "rows": [["Facility", facility or "—"],
                     ["Source PDF(s)", ", ".join(meta.get("files") or []) or "—"],
                     ["Language", meta.get("lang", "—")],
                     ["Overall score", overall],
                     ["Generated", stamp],
                     ["Sections", ", ".join(labels[t] for t in chosen)]],
            "note": "Draft decision-support output for SME review — not a substitute for "
                    "clinical judgment or local guideline alignment.",
        }

    core_ui.notification_show("Preparing PDF — rendering selected tabs…", duration=3)
    session = get_current_session()
    if session is not None:
        await session.send_custom_message("gaset_export_pdf", {
            "tabs": [{"value": t, "label": labels[t]} for t in chosen],
            "cover": cover,
            "expand": bool(input.export_expand()),
            "orientation": input.export_orientation(),
            "paper": "letter",          # change to "A4" for international users
            "filename": filename,
            "max_wait_ms": 8000,
        })

# ---------- Calcs ----------
@reactive.calc
def form_values():
    """Current answer for every editable item (falls back to the PDF value)."""
    defs = geo_defaults.get()
    values = {}
    for num in CANONICAL:
        try:
            val = input[f"q_{num}"]()
        except Exception:
            val = None
        if val is None:
            val = defs.get(num)
        if num in (6, 35):
            if val is None:
                continue                      # no PDF / not rendered yet
            val = _as_6a_indices(val) if num == 6 else _as_35a_letters(val)
        values[num] = val
    return values

@reactive.calc
def live_special():
    """PDF special data with 6A / 35A overridden by the current form selections."""
    sp = dict(pdf_special.get() or {})
    try:
        v6c = input["q_6c"]()
    except Exception:
        v6c = None
    if v6c is not None:                       # form answer overrides the PDF's 6C
        sp["6C"] = {"yes": True, "no": False}.get(v6c)
    vals = form_values()
    if 6 in vals:
        sp[6] = list(vals[6])
    if 35 in vals:
        chosen = set(vals[35])
        sp["35A"] = [l in chosen for l in THIRTYFIVE_LETTERS]
        sp[35] = len(chosen)
    return sp


@reactive.calc
def all_scores():
    per = score_values(form_values(), pdf_special.get())
    domains, te, tp = aggregate_scores(per)
    return per, domains, te, tp

@reactive.calc
def action_plan_ctx():
    return {"micro": input.ctx_micro(), "ehr": input.ctx_ehr()}

@reactive.calc
def action_plan_eval():
    per, _domains, _te, _tp = all_scores()
    return evaluate_tiers(per, live_special(), action_plan_ctx(), ACTION_PLAN_TEMPLATE)

@reactive.calc
def action_plan_docx():
    _per, _domains, te, tp = all_scores()
    return build_action_plan_docx(action_plan_eval(), te, tp,
                                  facility=(input.ctx_facility() or "").strip(),
                                  ctx=action_plan_ctx())
@reactive.calc
def ts_dataset():
    """Dated, scored, chronologically sorted assessments for trend analysis."""
    pts = []
    for r in ts_records.get():
        if not r["ok"]:
            continue
        try:
            d = input[f"ts_date_{r['uid']}"]()
        except Exception:
            d = None
        d = d or r["date"]
        if d is None:
            continue
        pts.append({"label": r["name"], "date": d, "per": r["per"]})

    if input.ts_include_current() and parsed_domains.get():
        per, _d, _e, _t = all_scores()
        name = (pdf_meta.get() or {}).get("name", "Current assessment")
        pts.append({"label": f"{name} (live)",
                    "date": input.ts_current_date() or date.today(), "per": dict(per)})

    for p in pts:
        p["domains"], p["te"], p["tp"] = aggregate_scores(p["per"])
        p["dpct"] = {dn: (de / dp * 100 if dp else 0) for dn, _n, de, dp in p["domains"]}
        p["overall"] = p["te"] / p["tp"] * 100 if p["tp"] else 0
    pts.sort(key=lambda p: (p["date"], p["label"]))
    return pts

_TIER_LABELS = dict(parse_action_template(ACTION_PLAN_TEMPLATE)[0]["tiers"])

def analysis_assessments():
    """Every loaded assessment, in the shape analysis_rows() expects."""
    out = []
    ctx = action_plan_ctx()
    if parsed_domains.get():
        per, _d, _e, _t = all_scores()
        meta = pdf_meta.get() or {}
        files = meta.get("files") or []
        out.append({"source": "current", "assessment_id": "current",
                    "facility": (input.ctx_facility() or "").strip() or meta.get("name", ""),
                    "date": next((date_from_filename(f) for f in files if date_from_filename(f)), None),
                    "n_files": len(files), "ctx": ctx, "per": per, "answers": form_values(),
                    "recs": action_plan_eval()["recs"]})
    ts_dates = {p["label"]: p["date"] for p in ts_dataset()}
    for r in ts_records.get():
        if not r["ok"]:
            continue
        full = "answers" in r
        ev = evaluate_with_coverage(r["per"], r.get("special") or {}, ctx, ACTION_PLAN_TEMPLATE, full)
        out.append({"source": "trends", "assessment_id": f"trends-{r['uid']}",
                    "facility": (input.ctx_facility() or "").strip(),
                    "date": ts_dates.get(r["name"], r["date"]), "n_files": 1, "ctx": ctx,
                    "per": r["per"], "answers": r.get("answers"), "recs": ev["recs"]})
    labels = mf_labels()
    for i, f in enumerate(mf_compiled()["facilities"], 1):
        out.append({"source": "facilities", "assessment_id": f"facility-{i}",
                    "facility": labels[f["key"]], "date": f["date"], "n_files": len(f["files"]),
                    "ctx": f["ctx"], "per": f["per"], "answers": f["answers"], "recs": f["recs"]})
    return out

@reactive.calc
def mf_names():
    """Facility name typed for each file (falls back to the name guessed from the filename)."""
    out = {}
    for r in mf_records.get():
        if not r["ok"]:
            continue
        try:
            v = input[f"mf_name_{r['uid']}"]()
        except Exception:
            v = None
        out[r["uid"]] = r["facility"] if v is None else v
    return out

@reactive.calc
def mf_groups():
    """Facilities in upload order: [{key, name, n}]."""
    groups = {}
    for r in mf_records.get():
        if not r["ok"]:
            continue
        nm = (mf_names().get(r["uid"]) or "").strip() or r["facility"]
        g = groups.setdefault(_fac_key(nm), {"key": _fac_key(nm), "name": nm, "n": 0})
        g["n"] += 1
    return list(groups.values())

@reactive.calc
def mf_ctxs():
    out = {}
    for g in mf_groups():
        sid, ctx = _fac_sid(g["key"]), {}
        for k in ("micro", "ehr"):
            try:
                v = input[f"mf_{k}_{sid}"]()
            except Exception:
                v = None
            ctx[k] = "no" if v is False else "yes"
        out[g["key"]] = ctx
    return out

@reactive.calc
def mf_compiled():
    return compile_facilities(mf_records.get(), mf_names(), mf_ctxs(), ACTION_PLAN_TEMPLATE)

@reactive.calc
def mf_labels():
    """Display name per facility key, honouring the anonymize switch."""
    anon = input.mf_anon()
    return {f["key"]: (anon_label(i) if anon else f["name"])
            for i, f in enumerate(mf_compiled()["facilities"])}

@reactive.effect
async def _push_badges():
    _ = parsed_domains.get()
    _ = reset_counter.get()
    per, _d, _e, _t = all_scores()
    vals = form_values()
    merged = pdf_merge()
    multi = len(merged["good"]) > 1
    pos = {f["uid"]: i for i, f in enumerate(pdf_files.get(), 1)}
    session = get_current_session()
    if session is None:
        return
    items = {}
    for num in CANONICAL:
        e, p = per.get(num, (None, None))
        blank = CANONICAL[num]["type"] == "ypn" and vals.get(num) in (None, BLANK)
        if e is None:
            html = "—"
        else:
            html = f"{e:g} / {p:g}" + (" · blank" if blank else "")
            if multi:
                edited = _norm_answer(num, vals.get(num)) != _norm_answer(num, merged["defaults"].get(num))
                srcs = merged["sources"].get(num) or []
                if edited:
                    html += " · ✎ edited"
                elif srcs:
                    html += " · 📄" + ",".join(str(pos[u]) for u in srcs if u in pos)
                c = merged["conflicts"].get(num)
                if c and not c["resolved"]:
                    html += " · ⚠️ conflict"
        items[f"badge_q_{num}"] = {"html": html,
                                   "bg": "#757575" if blank else score_color(e, p)}
    await session.send_custom_message("update_badges", {"items": items})

# =====================================================================
# ---------- UI: sidebar (visible on every tab) ----------
# =====================================================================
with ui.sidebar():
    @render.ui
    def sidebar_title():
        return core_ui.h4(LANGS[current_lang.get()]["ui_upload"])

    ui.input_file("pdf_file", "PDF(s)", accept=[".pdf"], multiple=True)
    core_ui.tags.small("Upload one or more G-ASET PDFs. Partially completed forms are combined "
                       "into one facility assessment; files are added to the current set.",
                       class_="text-muted d-block mb-2")
    ui.input_action_button("start_blank", "📝 Start a blank assessment",
                           class_="btn-outline-primary btn-sm", width="100%")
    core_ui.tags.small("No fillable PDF (e.g. a printed copy or paper form)? Start a blank "
                       "assessment and enter the answers by hand.",
                       class_="text-muted d-block mb-2 mt-1")
    ui.input_select("lang_override", "Language / Idioma / Langue / Idioma:",
                    choices={"auto": "Auto-detect", **{c: v["name"] for c, v in LANGS.items()}},
                    selected="auto")

    @render.ui
    def sidebar_desc():
        return core_ui.markdown(LANGS[current_lang.get()]["ui_desc"])

    ui.input_action_button("toggle_lock", "🔒 Unlock form", class_="btn-warning", width="100%")
    ui.input_action_button("reset_form", "↺ Reset to PDF values", class_="btn-secondary", width="100%")
    ui.input_action_button("export_pdf", "📄 Export to PDF", class_="btn-success", width="100%")

    @render.download(label="⬇️ Analysis dataset (CSV)",
                     filename=lambda: f"gaset_analysis_dataset_{date.today().isoformat()}.csv")
    def download_analysis_dataset():
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=ANALYSIS_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for a in analysis_assessments():
            w.writerows(analysis_rows(a, _TIER_LABELS, item_stems.get()))
        yield "\ufeff" + buf.getvalue()           # BOM so Excel shows accents correctly

    core_ui.tags.details(
        core_ui.tags.summary("What's in the analysis dataset?", style="cursor:pointer;"),
        core_ui.markdown(
            "One tidy CSV of everything loaded: the sidebar assessment (`source = current`), "
            "Trends uploads (`trends`) and Facilities uploads (`facilities`).\n\n"
            "Each row is one measurement; filter on `record_type`:\n"
            "- `overall`, `domain`: earned / possible / pct\n"
            "- `item`: score plus the `answer` given\n"
            "- `recommendation`: action-plan `outcome` and tier\n\n"
            "Use it in Excel (PivotTable), Power BI, Google Sheets or Datawrapper. "
            "Facility names follow the Facilities tab's anonymize switch. "
            "Trends uploads use the Action Plan tab's context answers."),
        class_="small text-muted mt-1")

    @render.ui
    def lock_status():
        cfg = LANGS[current_lang.get()]
        msg, color = ((cfg["ui_locked_msg"], "#c62828") if form_locked.get()
                      else (cfg["ui_unlocked_msg"], "#2e7d32"))
        return core_ui.p(msg, style=f"color:{color}; font-weight:600; margin-top:8px;")

# =====================================================================
# ---------- UI: main tabs ----------
# =====================================================================
with ui.navset_card_tab(id="main_tabs"):

    # ---------------- Tab 1: Assessment ----------------
    with ui.nav_panel("📝 Assessment", value = "assessment"):
        with ui.card():
            @render.ui
            def status_header():
                return core_ui.card_header(LANGS[current_lang.get()]["ui_status"])

            @render.ui
            def pdf_status():
                meta = pdf_meta.get()
                files = pdf_files.get()
                cfg = LANGS[current_lang.get()]

                if not files:
                    return core_ui.p(cfg["ui_no_pdf"], class_="text-muted")
                if meta and "error" in meta:
                    return core_ui.tags.pre(meta["error"], style="color:red; white-space:pre-wrap;")
                n_items = len(CANONICAL)
                rows = []
                for i, f in enumerate(files, 1):
                    if f.get("manual"):
                        status = "📝 Entered by hand on this tab"
                    elif f["recognized"]:
                        status = f"✅ {f['n_answered']} of {n_items} items answered"
                    elif f["error"]:
                        status = f"❌ {f['error']}"
                    else:
                        status = f"❌ {f.get('reason') or 'Not the standard G-ASET fillable form'} "\
                                 "This file is ignored."
                    rows.append(core_ui.tags.tr(
                        core_ui.tags.td(core_ui.tags.button(
                            "✕", type="button", class_="btn btn-outline-danger btn-sm py-0",
                            title=f"Remove {f['name']}", aria_label=f"Remove {f['name']}",
                            onclick=f"Shiny.setInputValue('pdf_remove', {f['uid']}, {{priority: 'event'}})")),
                        core_ui.tags.td(f"📄{i}", style="white-space:nowrap;"),
                        core_ui.tags.td(f["name"], style="word-break:break-all;"),
                        core_ui.tags.td(str(f["pages"]) if f["pages"] else "—", style="text-align:center;"),
                        core_ui.tags.td(core_ui.tags.small(status))))
                table = core_ui.tags.table(
                    core_ui.tags.thead(core_ui.tags.tr(
                        core_ui.tags.th(""), core_ui.tags.th("#"), core_ui.tags.th("File"),
                        core_ui.tags.th("Pages"), core_ui.tags.th("Status"))),
                    core_ui.tags.tbody(*rows),
                    class_="table table-sm align-middle mb-2", style="font-size:0.9em;")
                clear_btn = core_ui.tags.button(
                    "🗑 Remove all PDFs", type="button", class_="btn btn-outline-danger btn-sm",
                    onclick="Shiny.setInputValue('pdf_clear', Date.now(), {priority: 'event'})")

                merged = pdf_merge()
                good = merged["good"]
                if not good:
                    hint = " See the Diagnostics tab." if SHOW_DIAGNOSTICS else ""
                    return core_ui.TagList(table, core_ui.p(
                        "⚠️ None of the uploaded PDFs can be scored; see the reason next to each "
                        f"file above. You can also start a blank assessment from the sidebar.{hint}",
                        style="color:#c62828; font-weight:600;"),
                        clear_btn)
                n_answered = sum(1 for n in CANONICAL if merged["sources"].get(n))
                n_conf = len(merged["conflicts"])
                n_open = sum(1 for c in merged["conflicts"].values() if not c["resolved"])
                summary = None
                if len(good) > 1:
                    conf_txt = ""
                    if n_conf:
                        conf_txt = (f" · ⚠️ {n_open} conflict(s) need review" if n_open
                                    else f" · ✅ {n_conf} conflict(s) resolved")
                    summary = core_ui.p(
                        core_ui.strong(f"Compiled from {len(good)} PDFs: "),
                        f"{n_answered} of {n_items} items answered{conf_txt}. "
                        "Each score badge shows which file (📄#) supplied the answer.",
                        class_="mb-1")
                n_blank = merged["n_blank"] if any(not f.get("manual") for f in good) else 0
                blank = core_ui.p(
                    f"⚠️ {n_blank} Yes/Partial/No item(s) were blank in "
                    + ("the PDF" if len(good) == 1 else "every PDF")
                    + ". They are marked “Not answered” (gray badge) and score 0.",
                    style="color:#ef6c00;font-weight:600;") if n_blank else None
                return core_ui.TagList(table, summary, blank, clear_btn)

        @render.ui
        def pdf_conflicts():
            merged = pdf_merge()
            conf = merged["conflicts"]
            if not conf:
                return None
            pos = {f["uid"]: i for i, f in enumerate(pdf_files.get(), 1)}
            stems = item_stems.get()
            n_open = sum(1 for c in conf.values() if not c["resolved"])
            blocks = []
            for num in sorted(conf):
                c = conf[num]
                stem = TABLE_ITEM_TEXT.get(num) if num in (6, 35) else stems.get(num, f"Item {num}")
                opts = []
                for uid, name, val in c["options"]:
                    in_use = uid == c["pick"]
                    if in_use and c["resolved"]:
                        action = core_ui.span("✓ In use", style="color:#2e7d32;font-weight:600;")
                    else:
                        action = core_ui.tags.button(
                            "Confirm this answer" if in_use else "Use this answer", type="button",
                            class_="btn btn-sm " + ("btn-warning" if in_use else "btn-outline-primary"),
                            onclick=f"Shiny.setInputValue('conf_pick', {{num: {num}, uid: {uid}}}, "
                                    f"{{priority: 'event'}})")
                    opts.append(core_ui.tags.tr(
                        core_ui.tags.td(f"📄{pos.get(uid, '?')} {name}",
                                        style="word-break:break-all;width:35%;"),
                        core_ui.tags.td(_answer_text(num, val)),
                        core_ui.tags.td(action, style="white-space:nowrap;text-align:right;"),
                        style="background:#f1f8e9;" if in_use else None))
                status = (core_ui.span("✅ resolved", style="color:#2e7d32;") if c["resolved"]
                          else core_ui.span("⚠️ using newest file until confirmed", style="color:#ef6c00;"))
                blocks.append(core_ui.div(
                    core_ui.p(core_ui.strong(f"Item {num}: "), _truncate(str(stem), 160), " — ", status,
                              class_="mb-1"),
                    core_ui.tags.table(core_ui.tags.tbody(*opts),
                                       class_="table table-sm align-middle mb-3", style="font-size:0.9em;")))
            header = (f"⚠️ {n_open} of {len(conf)} answer conflict(s) need review" if n_open
                      else f"✅ All {len(conf)} answer conflict(s) resolved")
            return core_ui.card(
                core_ui.card_header(header, style="background:#fff3cd;" if n_open else "background:#e8f5e9;"),
                core_ui.p("These items were answered differently in different PDFs. Choose the answer "
                          "that reflects the facility; your choice updates the form and all scores.",
                          class_="text-muted small"),
                *blocks)

        core_ui.div(id="dynamic_form_container")

        

    # ---------------- Tab 2: Scores ----------------
    with ui.nav_panel("📊 Scores", value = "score"):
        with ui.card():
            @render.ui
            def scores_header():
                return core_ui.card_header(LANGS[current_lang.get()]["ui_scores"])

            @render.ui
            def score_table():
                per, domains, te, tp = all_scores()
                cfg = LANGS[current_lang.get()]
                if not parsed_domains.get():
                    return core_ui.p(cfg["ui_scores_later"], class_="text-muted")
                rows = []
                for _, name, de, dp in domains:
                    pct = (de / dp * 100) if dp else 0
                    rows.append(core_ui.tags.tr(
                        core_ui.tags.td(name),
                        core_ui.tags.td(f"{de:g} / {dp}", style="text-align:center;"),
                        core_ui.tags.td(f"{pct:.1f}%", style="text-align:center;")))
                overall = (te / tp * 100) if tp else 0
                rows.append(core_ui.tags.tr(
                    core_ui.tags.td(core_ui.strong(cfg["ui_overall"])),
                    core_ui.tags.td(core_ui.strong(f"{te:g} / {tp:g}"), style="text-align:center;"),
                    core_ui.tags.td(core_ui.strong(f"{overall:.1f}%"), style="text-align:center;"),
                    style="background:#e8f4f8;"))
                return core_ui.tags.table(
                    core_ui.tags.thead(core_ui.tags.tr(
                        core_ui.tags.th(cfg["ui_domain"]),
                        core_ui.tags.th(cfg["ui_score"], style="text-align:center;"),
                        core_ui.tags.th(cfg["ui_pct"], style="text-align:center;"))),
                    core_ui.tags.tbody(*rows),
                    class_="table table-striped table-bordered")

            @render.download(label="⬇️ Download scores (CSV)", filename="gaset_scores.csv")
            def download_scores():
                per, domains, te, tp = all_scores()
                buf = io.StringIO(); w = csv.writer(buf)
                w.writerow(["Item", "Earned", "Possible"])
                for num in sorted(CANONICAL):
                    e, p = per.get(num, (None, None))
                    w.writerow([num, "" if e is None else f"{e:g}", f"{p:g}"])
                w.writerow([])
                w.writerow(["Domain", "Earned", "Possible", "Percentage"])
                for _, name, de, dp in domains:
                    w.writerow([name, f"{de:g}", dp, f"{(de/dp*100 if dp else 0):.1f}%"])
                w.writerow(["OVERALL", f"{te:g}", f"{tp:g}", f"{(te/tp*100 if tp else 0):.1f}%"])
                yield buf.getvalue()

        
        with ui.card():
            ui.card_header("📊 Domain score chart")

            @render.ui
            def domain_score_chart():
                cfg = LANGS[current_lang.get()]
                if not parsed_domains.get():
                    return core_ui.p(cfg["ui_scores_later"], class_="text-muted")
                _per, domains, te, tp = all_scores()
                return core_ui.HTML(svg_domain_bar_chart(domains, te, tp, cfg["ui_overall"]))

    # ---------------- Tab 3: Action Plan ----------------
    with ui.nav_panel("🧭 Action Plan", value="action_plan"):
        with ui.layout_columns(col_widths=[3, 9]):
            with ui.card():
                ui.card_header("⚙️ Facility & downloads")
                ui.input_text("ctx_facility", "Facility name (optional)", "")

                @render.download(label="⬇️ Download full action plan (.docx)",
                                 filename=lambda: f"gaset_action_plan_{date.today().isoformat()}.docx")
                def download_action_plan():
                    yield action_plan_docx()

                core_ui.tags.hr()
                core_ui.h6("📝 Custom action plan")

                @render.ui
                def ap_plan_status():
                    store = plan_store.get()
                    sel = [k for k, v in store.items() if v.get("selected")]
                    if not sel:
                        return core_ui.p("Tick “Add to my plan” on any recommendation to start "
                                         "building a customized plan.", class_="text-muted small")
                    no_owner = sum(1 for k in sel if not (store[k].get("owner") or "").strip())
                    no_date = sum(1 for k in sel if not store[k].get("date"))
                    overdue = sum(1 for k in sel if _is_overdue(store[k].get("date", ""), "gap"))
                    notes = [f"{no_owner} without an owner"] if no_owner else []
                    notes += [f"{no_date} without a target date"] if no_date else []
                    notes += [f"⚠️ {overdue} past due"] if overdue else []
                    return core_ui.p(core_ui.strong(f"{len(sel)} recommendation(s) selected"),
                                     core_ui.tags.br(),
                                     core_ui.tags.small(" · ".join(notes) or "✅ All have owners and dates",
                                                        class_="text-muted"))

                ui.input_switch("ap_only_selected", "Show only my selected recommendations", False)

                @render.download(label="⬇️ My custom action plan (.docx)",
                                 filename=lambda: f"gaset_custom_plan_{date.today().isoformat()}.docx")
                def download_custom_plan_docx():
                    yield build_custom_plan_docx(action_plan_eval(), plan_store.get(),
                                                 facility=(input.ctx_facility() or "").strip())

                @render.download(label="⬇️ My custom action plan (.csv)",
                                 filename=lambda: f"gaset_custom_plan_{date.today().isoformat()}.csv")
                def download_custom_plan_csv():
                    buf = io.StringIO(); w = csv.writer(buf)
                    w.writerow(["rec_id", "selected", "tier", "domain", "title", "current_status",
                                "accountable_owner", "target_date", "implementation_notes",
                                "recommended_action"])
                    for x in _custom_plan_rows(action_plan_eval(), plan_store.get()):
                        r = x["r"]
                        w.writerow([r["id"], "yes", x["tier"], r["domain"], r["title"],
                                    x["status"].split(" ", 1)[-1], x["owner"], x["date"],
                                    x["notes"], _rec_body(r)])
                    yield "\ufeff" + buf.getvalue()      # BOM so Excel shows accents correctly

                ui.input_file("ap_import", "Resume a saved plan (.csv)", accept=[".csv"], multiple=False)
                ui.input_action_button("ap_clear", "Clear all selections",
                                       class_="btn-outline-danger btn-sm")

            with ui.card():
                ui.card_header("🧭 Action Plan")

                @render.ui
                def action_plan_summary():
                    if not parsed_domains.get():
                        return core_ui.p("Upload a recognized G-ASET PDF (or start a blank "
                                         "assessment) to generate a plan.", class_="text-muted")
                    _per, _d, te, tp = all_scores()
                    return _plan_summary(action_plan_eval(), te, tp, action_plan_ctx())

                with ui.card(class_="ap-controls"):
                    ui.card_header("⚙️ Facility context & filters")
                    with ui.layout_columns(col_widths=[6, 6]):
                        ui.input_radio_buttons(
                            "ctx_micro",
                            "Does the facility have access to a clinical microbiology laboratory "
                            "(on-site or off-site)?",
                            {"yes": "Yes", "no": "No"}, selected="yes", inline=True)
                        ui.input_radio_buttons(
                            "ctx_ehr",
                            "Does the facility have access to electronic data sources "
                            "(e.g., electronic health record, electronic pharmacy or laboratory data)?",
                            {"yes": "Yes", "no": "No"}, selected="yes", inline=True)
                    core_ui.tags.small("Recommendations that depend on a resource answered “No” are "
                                       "hidden and excluded from tier progress.",
                                       class_="text-muted d-block mb-2")
                    with ui.layout_columns(col_widths=[6, 6]):
                        ui.input_checkbox_group(
                            "ap_status_filter", "Show recommendations that are",
                            {"gap": "🔴 Not in place", "partial": "🟠 Partially in place"},
                            selected=["gap", "partial"], inline=True)
                        ui.input_switch("ap_show_completed", "Expand completed recommendations", False)

                @render.ui
                def action_plan_view():
                    if not parsed_domains.get():
                        return None
                    ev = action_plan_eval()
                    _per, _d, te, tp = all_scores()
                    _ = plan_ui_version.get()                  # re-render after import / clear
                    with reactive.isolate():                   # typing never triggers a re-render
                        store = plan_store.get()
                    entry = lambda r: store.get(r["id"], _EMPTY_ENTRY)
                    open_attr = {"open": ""} if input.ap_show_completed() else {}

                    parts = []
                    for t in ev["tiers"]:
                        tier_parts = [_tier_banner(t)]
                        if t["gaps"]:
                            tier_parts.extend(_rec_card(r, entry(r)) for r in t["gaps"])
                            tier_parts.append(core_ui.p(
                                "No recommendations in this tier match the status filter.",
                                class_="ap-filter-empty text-muted small"))
                        else:
                            tier_parts.append(core_ui.p(
                                "✅ All recommendations in this tier are complete.",
                                class_="ap-tier-allmet", style="color:#2e7d32;font-weight:600;"))
                        if t["met"]:
                            tier_parts.append(core_ui.tags.details(
                                core_ui.tags.summary(f"✅ {len(t['met'])} completed recommendation(s) "
                                                     f"— click to show",
                                                     style="cursor:pointer;color:#2e7d32;font-weight:600;"),
                                *[_rec_card(r, entry(r)) for r in t["met"]],
                                style="margin:6px 0 10px 0;", **open_attr))
                        if t["hidden"]:
                            tier_parts.append(core_ui.tags.details(
                                core_ui.tags.summary(f"🚫 {len(t['hidden'])} not applicable in this context",
                                                     style="cursor:pointer;color:#757575;"),
                                core_ui.tags.ul(*[core_ui.tags.li(f"{r['title']} — {r['reason']}")
                                                  for r in t["hidden"]], style="font-size:0.9em;"),
                                class_="ap-hidden-list", style="margin:6px 0 10px 0;"))
                        parts.append(core_ui.tags.details(*tier_parts, class_="ap-tier",
                                                          data_tier=t["key"]))
                    return core_ui.TagList(*parts)

        with ui.card():
            ui.card_header("🔍 Why these recommendations? (rule trace)")

            @render.ui
            def action_plan_trace():
                if not parsed_domains.get():
                    return core_ui.p("Upload a recognized G-ASET PDF first.", class_="text-muted")
                ev = action_plan_eval()
                stems = item_stems.get()
                tier_label = dict(ev["meta"]["tiers"])
                rows = []
                for r in ev["recs"]:
                    label, col = _OUTCOME_STYLE[r["outcome"]]
                    comps = core_ui.TagList(*[core_ui.div(
                        f"{COMP_STATUS[c['status']]} {c['label']} "
                        f"({_pts(c['earned'])}/{_pts(c['possible'])}) ",
                        core_ui.tags.small(_item_label(c["item"], stems, 70), class_="text-muted"))
                        for c in r["comps"]])
                    rows.append(core_ui.tags.tr(
                        core_ui.tags.td(core_ui.tags.code(r["id"])),
                        core_ui.tags.td(tier_label.get(r["tier"], r["tier"])),
                        core_ui.tags.td(r["title"]),
                        core_ui.tags.td(core_ui.span(label, style=f"color:{col};font-weight:600;")),
                        core_ui.tags.td(comps),
                        core_ui.tags.td(core_ui.tags.small(r["reason"]))))
                problems = (core_ui.div(
                    core_ui.strong("⚠️ Template checks:"),
                    core_ui.tags.ul(*[core_ui.tags.li(p) for p in ev["problems"]]),
                    style="background:#fff3cd;border:1px solid #ffe08a;border-radius:6px;"
                          "padding:8px 12px;margin-bottom:8px;")
                    if ev["problems"] else
                    core_ui.p("✅ Template checks passed: every G-ASET item and item-35 activity "
                              "is assigned exactly once.", style="color:#2e7d32;"))
                counts = {k: sum(1 for r in ev["recs"] if r["outcome"] == k)
                          for k in ("gap", "partial", "met", "hidden")}
                return core_ui.TagList(problems, core_ui.tags.details(
                    core_ui.tags.summary(f"{counts['gap']} not in place · {counts['partial']} partial · "
                                         f"{counts['met']} complete · {counts['hidden']} not applicable"),
                    core_ui.tags.table(
                        core_ui.tags.thead(core_ui.tags.tr(
                            core_ui.tags.th("Rule"), core_ui.tags.th("Tier"),
                            core_ui.tags.th("Recommendation"), core_ui.tags.th("Outcome"),
                            core_ui.tags.th("Linked practices"), core_ui.tags.th("Reason"))),
                        core_ui.tags.tbody(*rows),
                        class_="table table-sm", style="font-size:0.85em;")))
            
    # ---------------- Tab 4: Trends (time series) ----------------
    with ui.nav_panel("📈 Trends", value = "trends"):
        with ui.layout_columns(col_widths=[5, 7]):
            with ui.card():
                ui.card_header("📥 Add assessments")
                ui.input_file("ts_files", "G-ASET PDFs and/or score CSVs",
                              accept=[".pdf", ".csv"], multiple=True)
                core_ui.markdown(
                    "Upload multiple completed G-ASET forms (or `gaset_scores.csv` exports from the "
                    "Scores tab). Files accumulate across uploads.\n\n"
                    "**Dates** are detected from the filename (e.g. `Facility_2024-03-15.pdf`, "
                    "`20240315`, `2024-03`), then from the PDF's modified date. "
                    "Check and correct each date in the table →")
                ui.input_switch("ts_include_current",
                                "Include the assessment loaded in the sidebar (with live edits)", False)
                ui.input_date("ts_current_date", "Date of that assessment", value=date.today())
                ui.input_switch("ts_show_domains", "Show individual domains on chart", True)
                ui.input_action_button("ts_clear", "🗑 Clear all uploaded assessments",
                                       class_="btn-outline-danger btn-sm")

            with ui.card():
                ui.card_header("🗂 Assessments & dates")

                @render.ui
                def ts_file_table():
                    recs = ts_records.get()
                    if not recs:
                        return core_ui.p("No assessments added yet.", class_="text-muted")
                    rows = []
                    for r in recs:
                        if r["ok"]:
                            iid = f"ts_date_{r['uid']}"
                            with reactive.isolate():          # keep user edits across re-renders
                                try:
                                    cur = input[iid]()
                                except Exception:
                                    cur = None
                            val = cur or r["date"]
                            date_cell = core_ui.input_date(
                                iid, None, value=val.isoformat() if val else None, width="150px")
                            status = "✅"
                            score = f"{r['overall']:.0f}%"
                            src = r["date_source"] or "⚠️ date not detected — please set"
                        else:
                            date_cell, status, score, src = "—", "❌", "—", r["error"]
                        rows.append(core_ui.tags.tr(
                            core_ui.tags.td(core_ui.tags.button(
                                "✕", type="button", class_="btn btn-outline-danger btn-sm py-0",
                                title=f"Remove {r['name']}", aria_label=f"Remove {r['name']}",
                                onclick=f"Shiny.setInputValue('ts_remove', {r['uid']}, "
                                        f"{{priority: 'event'}})")),
                            core_ui.tags.td(r["name"], style="word-break:break-all;"),
                            core_ui.tags.td(status, style="text-align:center;"),
                            core_ui.tags.td(score, style="text-align:center;"),
                            core_ui.tags.td(date_cell),
                            core_ui.tags.td(core_ui.tags.small(src))))
                    return core_ui.tags.table(
                        core_ui.tags.thead(core_ui.tags.tr(
                            core_ui.tags.th(""), core_ui.tags.th("File"), core_ui.tags.th("OK"),
                            core_ui.tags.th("Overall"), core_ui.tags.th("Assessment date"),
                            core_ui.tags.th("Date source / note"))),
                        core_ui.tags.tbody(*rows),
                        class_="table table-sm align-middle", style="font-size:0.9em;")

        with ui.card():
            ui.card_header("🔎 Key findings")

            @render.ui
            def ts_insights():
                pts = ts_dataset()
                if not pts:
                    return core_ui.p("Add two or more dated G-ASET assessments to see trends.",
                                     class_="text-muted")
                if len(pts) < 2:
                    return core_ui.p("Only one dated assessment so far — add at least one more "
                                     "to compute change and trend.", class_="text-muted")
                first, last = pts[0], pts[-1]
                months = (last["date"] - first["date"]).days / 30.44
                summ = {r["key"]: r for r in trend_summary(pts)}
                dom_rows = [summ[d] for d in DOMAIN_ITEMS]
                best = max(dom_rows, key=lambda r: r["d_base"])
                worst = min(dom_rows, key=lambda r: r["d_base"])
                below = [DOMAIN_SHORT[r["key"]] for r in dom_rows if r["latest"] <= 50]
                up, down = item_changes(pts[-2], last)
                o = summ["overall"]

                lines = [
                    f"- **Overall:** {o['baseline']:.1f}% → {o['latest']:.1f}% "
                    f"(**{o['d_base']:+.1f} pp**) across **{len(pts)}** assessments "
                    f"spanning **{months:.1f} months**.",
                    f"- **Trend:** {o['direction']}"
                    + (f" ({o['slope']:+.1f} pp/year)" if o["slope"] is not None else "") + ".",
                    f"- **Largest gain:** {DOMAIN_SHORT[best['key']]} ({best['d_base']:+.1f} pp).",
                ]
                if worst["d_base"] < 0:
                    lines.append(f"- **Largest decline:** {DOMAIN_SHORT[worst['key']]} "
                                 f"({worst['d_base']:+.1f} pp).")
                lines.append("- **Domains at or below 50% in latest assessment:** "
                             + (", ".join(below) if below else "none 🎉"))
                lines.append(f"- **Since previous assessment:** {len(up)} items improved, "
                             f"{len(down)} regressed.")
                lines.append("\n*pp = percentage points. Slopes are descriptive (least-squares across "
                             "all assessments); interpret with "
                             "caution when there are few assessments.*")
                return core_ui.markdown("\n".join(lines))

        with ui.card():
            ui.card_header("📈 Scores over time")

            @render.ui
            def ts_chart():
                pts = ts_dataset()
                if not pts:
                    return core_ui.p("Chart will appear once assessments are added.",
                                     class_="text-muted")
                return core_ui.HTML(svg_trend_chart(pts, show_domains=input.ts_show_domains()))

        with ui.card():
            ui.card_header("🟥🟨🟩 Domain score matrix")

            @render.ui
            def ts_heatmap():
                pts = ts_dataset()
                if not pts:
                    return core_ui.p("No dated assessments yet.", class_="text-muted")
                head = [core_ui.tags.th("Date"), core_ui.tags.th("Assessment")]
                head += [core_ui.tags.th(DOMAIN_SHORT[d], style="text-align:center;")
                         for d in DOMAIN_ITEMS]
                head.append(core_ui.tags.th("Overall", style="text-align:center;"))
                rows = []
                for p in pts:
                    cells = [core_ui.tags.td(p["date"].isoformat()),
                             core_ui.tags.td(p["label"], style="word-break:break-all;")]
                    for dn, _n, de, dp in p["domains"]:
                        cells.append(_pct_cell(p["dpct"][dn], title=f"{de:g} / {dp}"))
                    cells.append(_pct_cell(p["overall"], title=f"{p['te']:g} / {p['tp']:g}"))
                    rows.append(core_ui.tags.tr(*cells))
                return core_ui.TagList(
                    core_ui.tags.table(core_ui.tags.thead(core_ui.tags.tr(*head)),
                                       core_ui.tags.tbody(*rows),
                                       class_="table table-bordered table-sm"),
                    core_ui.tags.small("≤ 50% red · 51–80% yellow · > 80% green. "
                                       "Hover a cell for earned / possible points.",
                                       class_="text-muted"))

        with ui.card():
            ui.card_header("📐 Trend summary by domain")

            @render.ui
            def ts_trend_table():
                pts = ts_dataset()
                if len(pts) < 2:
                    return core_ui.p("Requires at least two dated assessments.", class_="text-muted")
                rows = []
                for r in trend_summary(pts):
                    is_o = r["key"] == "overall"
                    rows.append(core_ui.tags.tr(
                        core_ui.tags.td(core_ui.strong(r["name"]) if is_o else r["name"]),
                        _pct_cell(r["baseline"]), _pct_cell(r["latest"]),
                        core_ui.tags.td(_delta_span(r["d_base"]), style="text-align:center;"),
                        core_ui.tags.td(_delta_span(r["d_prev"]), style="text-align:center;"),
                        core_ui.tags.td("—" if r["slope"] is None else f"{r['slope']:+.1f}",
                                        style="text-align:center;"),
                        core_ui.tags.td(r["direction"], style="text-align:center;"),
                        style="background:#e8f4f8;" if is_o else None))
                return core_ui.tags.table(
                    core_ui.tags.thead(core_ui.tags.tr(
                        core_ui.tags.th("Domain"),
                        core_ui.tags.th("Baseline", style="text-align:center;"),
                        core_ui.tags.th("Latest", style="text-align:center;"),
                        core_ui.tags.th("Δ since baseline", style="text-align:center;"),
                        core_ui.tags.th("Δ since previous", style="text-align:center;"),
                        core_ui.tags.th("Slope (pp/yr)", style="text-align:center;"),
                        core_ui.tags.th("Direction", style="text-align:center;"))),
                    core_ui.tags.tbody(*rows),
                    class_="table table-bordered table-sm")

        with ui.card():
            ui.card_header("🔁 Item-level changes (previous → latest)")

            @render.ui
            def ts_item_changes():
                pts = ts_dataset()
                if len(pts) < 2:
                    return core_ui.p("Requires at least two dated assessments.", class_="text-muted")
                prev, last = pts[-2], pts[-1]
                up, down = item_changes(prev, last)
                stems = item_stems.get()

                def _list(items, col):
                    if not items:
                        return core_ui.p("None.", class_="text-muted")
                    return core_ui.tags.ul(*[core_ui.tags.li(
                        core_ui.span(f"{a:g} → {b:g}",
                                     style=f"display:inline-block;padding:1px 7px;border-radius:9px;"
                                           f"background:{col};color:white;font-size:0.8em;"
                                           f"font-weight:600;margin-right:6px;"),
                        core_ui.strong(f"D{ITEM_DOMAIN[n]} · "), _item_label(n, stems))
                        for n, a, b in items], style="padding-left:1.1em;")

                return core_ui.TagList(
                    core_ui.p(core_ui.tags.small(
                        f"Comparing {prev['date'].isoformat()} ({prev['label']}) → "
                        f"{last['date'].isoformat()} ({last['label']})", class_="text-muted")),
                    core_ui.div(
                        core_ui.div(core_ui.h6(f"▼ Regressed ({len(down)})", style="color:#c62828;"),
                                    _list(down, "#c62828"), class_="col-md-6"),
                        core_ui.div(core_ui.h6(f"▲ Improved ({len(up)})", style="color:#2e7d32;"),
                                    _list(up, "#2e7d32"), class_="col-md-6"),
                        class_="row"))

        with ui.card():
            ui.card_header("⬇️ Export trend data")

            @render.download(label="⬇️ Domain trends (CSV, long format)",
                             filename=lambda: f"gaset_trends_{date.today().isoformat()}.csv")
            def download_trends():
                pts = ts_dataset()
                buf = io.StringIO(); w = csv.writer(buf)
                w.writerow(["date", "assessment", "domain", "earned", "possible", "percent"])
                for p in pts:
                    for _dn, name, de, dp in p["domains"]:
                        w.writerow([p["date"].isoformat(), p["label"], name,
                                    f"{de:g}", dp, f"{(de / dp * 100 if dp else 0):.1f}"])
                    w.writerow([p["date"].isoformat(), p["label"], "OVERALL",
                                f"{p['te']:g}", f"{p['tp']:g}", f"{p['overall']:.1f}"])
                yield buf.getvalue()

            @render.download(label="⬇️ Item-level matrix (CSV)",
                             filename=lambda: f"gaset_trend_items_{date.today().isoformat()}.csv")
            def download_trend_items():
                pts = ts_dataset()
                buf = io.StringIO(); w = csv.writer(buf)
                w.writerow(["item", "domain"] + [f"{p['date'].isoformat()} | {p['label']}" for p in pts])
                for n in sorted(CANONICAL):
                    w.writerow([n, ITEM_DOMAIN[n]] + [
                        "" if p["per"].get(n, (None, 0))[0] is None
                        else f"{p['per'][n][0]:g}" for p in pts])
                yield buf.getvalue()

    # ---------------- Tab: Facilities (multi-facility comparison) ----------------
    with ui.nav_panel("🏥 Facilities", value="facilities"):
        with ui.layout_columns(col_widths=[5, 7]):
            with ui.card():
                ui.card_header("📥 Add facility assessments")
                ui.input_file("mf_files", "G-ASET PDFs and/or score CSVs",
                              accept=[".pdf", ".csv"], multiple=True)
                core_ui.markdown(
                    "Upload one file per facility, or several partially completed PDFs for the same "
                    "facility. Files with the same **facility name** are combined; where they answer "
                    "an item differently, the newest upload is used.\n\n"
                    "Facility names are guessed from the filenames. Check and edit them in the "
                    "table →\n\n"
                    "Score CSVs don't record the 35A activities or the 6C team leader, so "
                    "recommendations that depend on them are left out for CSV-only facilities.")
                ui.input_switch("mf_anon", "Anonymize facility names (Facility A, B, C…)", False)
                ui.input_action_button("mf_clear", "🗑 Clear all facility files",
                                       class_="btn-outline-danger btn-sm")

            with ui.card():
                ui.card_header("🗂 Files & facility names")

                @render.ui
                def mf_file_table():
                    recs = mf_records.get()
                    if not recs:
                        return core_ui.p("No files added yet.", class_="text-muted")
                    rows = []
                    for r in recs:
                        if r["ok"]:
                            iid = f"mf_name_{r['uid']}"
                            with reactive.isolate():          # keep typed names across re-renders
                                try:
                                    cur = input[iid]()
                                except Exception:
                                    cur = None
                            name_cell = core_ui.input_text(
                                iid, None, value=r["facility"] if cur is None else cur, width="100%")
                            status = "✅ PDF" if r["kind"] == "pdf" else "✅ CSV"
                        else:
                            name_cell, status = core_ui.tags.small(r["error"]), "❌"
                        rows.append(core_ui.tags.tr(
                            core_ui.tags.td(core_ui.tags.button(
                                "✕", type="button", class_="btn btn-outline-danger btn-sm py-0",
                                title=f"Remove {r['name']}", aria_label=f"Remove {r['name']}",
                                onclick=f"Shiny.setInputValue('mf_remove', {r['uid']}, "
                                        f"{{priority: 'event'}})")),
                            core_ui.tags.td(r["name"], style="word-break:break-all;width:40%;"),
                            core_ui.tags.td(status, style="white-space:nowrap;"),
                            core_ui.tags.td(name_cell)))
                    return core_ui.div(core_ui.tags.table(
                        core_ui.tags.thead(core_ui.tags.tr(
                            core_ui.tags.th(""), core_ui.tags.th("File"), core_ui.tags.th("Type"),
                            core_ui.tags.th("Facility name"))),
                        core_ui.tags.tbody(*rows),
                        class_="table table-sm align-middle", style="font-size:0.9em;"),
                        class_="mf-private" if input.mf_anon() else None)

                @render.ui
                def mf_ctx_table():
                    groups = mf_groups()
                    if not groups:
                        return None
                    rows = []
                    for g in groups:
                        sid = _fac_sid(g["key"])
                        cells = []
                        for k, label in (("micro", "Microbiology lab"), ("ehr", "Electronic data")):
                            iid = f"mf_{k}_{sid}"
                            with reactive.isolate():
                                try:
                                    cur = input[iid]()
                                except Exception:
                                    cur = None
                            cells.append(core_ui.tags.td(core_ui.input_checkbox(
                                iid, label, value=True if cur is None else cur)))
                        rows.append(core_ui.tags.tr(
                            core_ui.tags.td(core_ui.strong(g["name"]),
                                            core_ui.tags.small(f" · {g['n']} file(s)", class_="text-muted")),
                            *cells))
                    return core_ui.div(
                        core_ui.h6("Facility context", class_="mt-2"),
                        core_ui.tags.small("Untick a resource the facility does not have access to; "
                                           "recommendations that depend on it are then treated as "
                                           "not applicable for that facility.", class_="text-muted"),
                        core_ui.tags.table(core_ui.tags.tbody(*rows),
                                           class_="table table-sm align-middle mt-1",
                                           style="font-size:0.9em;"),
                        class_="mf-private" if input.mf_anon() else None)

        with ui.card():
            ui.card_header("📊 Facility comparison")

            @render.ui
            def mf_heatmap():
                facs = mf_compiled()["facilities"]
                if not facs:
                    return core_ui.p("Add assessments for two or more facilities to compare them.",
                                     class_="text-muted")
                labels = mf_labels()
                anon = input.mf_anon()
                cols = ([("Overall", lambda f: f["overall"])]
                        + [(DOMAIN_SHORT[d], lambda f, d=d: f["dpct"][d]) for d in DOMAIN_ITEMS]
                        + [("Tier 1 complete", lambda f: f["tier1"])])

                def pct_cell(v, star=False, bold=True):
                    if v is None:
                        return core_ui.tags.td("—", data_v="-1", style="text-align:center;")
                    return core_ui.tags.td(
                        f"{v:.0f}%" + ("*" if star else ""), data_v=f"{v:.4f}",
                        style=f"background:{band_color(v)};color:{band_text_color(v)};"
                              f"text-align:center;{'font-weight:600;' if bold else ''}{_PRINT_EXACT}")

                head = [core_ui.tags.th("Facility", class_="mf-sort", data_col="0", data_type="text"),
                        core_ui.tags.th("Files", class_="mf-sort", data_col="1",
                                        style="text-align:center;")]
                head += [core_ui.tags.th(c, class_="mf-sort", data_col=str(i + 2),
                                         style="text-align:center;") for i, (c, _fn) in enumerate(cols)]
                body = []
                for f in sorted(facs, key=lambda f: -f["overall"]):
                    tip = "; ".join(f["notes"]) if anon else "\n".join(f["files"] + f["notes"])
                    name = core_ui.TagList(labels[f["key"]], " ⚠️" if f["notes"] else "")
                    body.append(core_ui.tags.tr(
                        core_ui.tags.td(name, data_v=labels[f["key"]].casefold(), title=tip or None),
                        core_ui.tags.td(str(len(f["files"])), data_v=str(len(f["files"])),
                                        style="text-align:center;"),
                        *[pct_cell(fn(f), star=(c == "Tier 1 complete" and not f["full"]))
                          for c, fn in cols]))
                foot = None
                if len(facs) > 1:
                    foot = core_ui.tags.tfoot(core_ui.tags.tr(
                        core_ui.tags.td(core_ui.strong("Network median")), core_ui.tags.td(""),
                        *[pct_cell(_median([fn(f) for f in facs]), bold=True) for _c, fn in cols],
                        style="border-top:2px solid #455a64;"))
                notes = []
                if any(not f["full"] for f in facs):
                    notes.append("* CSV-only facility: Tier 1 excludes recommendations that need "
                                 "35A activities or the 6C team leader.")
                if any(f["notes"] for f in facs):
                    notes.append("⚠️ Hover a facility name for notes (e.g. answers that differed "
                                 "between its files).")
                if len(facs) == 1:
                    notes.append("Add at least one more facility to compare.")
                return core_ui.TagList(
                    core_ui.div(core_ui.tags.table(
                        core_ui.tags.thead(core_ui.tags.tr(*head)), core_ui.tags.tbody(*body), foot,
                        class_="table table-sm align-middle mf-sortable", style="font-size:0.9em;"),
                        style="overflow-x:auto;"),
                    core_ui.tags.small("Click a column header to sort. "
                                       "Colours: ≤50% red · 51–80% yellow · >80% green.",
                                       class_="text-muted d-block"),
                    *[core_ui.tags.small(n, class_="text-muted d-block") for n in notes])

            @render.download(label="⬇️ Comparison (CSV, long format)",
                             filename=lambda: f"gaset_facility_comparison_{date.today().isoformat()}.csv")
            def mf_download():
                facs = mf_compiled()["facilities"]
                labels = mf_labels()
                buf = io.StringIO(); w = csv.writer(buf)
                w.writerow(["facility", "n_files", "item", "domain", "earned", "possible"])
                item_dom = {n: d for d, items in DOMAIN_ITEMS.items() for n in items}
                for f in facs:
                    for n in sorted(f["per"]):
                        e, pmax = f["per"][n]
                        w.writerow([labels[f["key"]], len(f["files"]), n, item_dom.get(n, ""),
                                    "" if e is None else f"{e:g}", f"{pmax:g}"])
                yield "﻿" + buf.getvalue()

        with ui.card():
            ui.card_header("🚩 Common gaps across facilities")
            ui.input_select("mf_gap_tier", "Show", width="320px",
                            choices={"all": "All tiers",
                                     **{k: l for k, l in parse_action_template(ACTION_PLAN_TEMPLATE)[0]["tiers"]}},
                            selected="all")

            @render.ui
            def mf_gaps():
                comp = mf_compiled()
                facs = comp["facilities"]
                if len(facs) < 2:
                    return core_ui.p("Add assessments for at least two facilities to see shared gaps.",
                                     class_="text-muted")
                labels = mf_labels()
                tier_label = dict(comp["tiers"])
                rows = network_gaps(comp)
                if input.mf_gap_tier() != "all":
                    rows = [r for r in rows if r["tier"] == input.mf_gap_tier()]
                open_rows = [r for r in rows if r["pct_open"] > 0]
                n_done = len(rows) - len(open_rows)
                body = []
                for r in open_rows:
                    n = r["n"]
                    who = lambda o: ", ".join(labels[f["key"]] for f in facs
                                              if f["outcomes"].get(r["id"]) == o) or "none"
                    bar = core_ui.div(
                        *[core_ui.div(style=f"width:{r[k] / n * 100:.1f}%;background:{col};")
                          for k, col in (("gap", "#c62828"), ("partial", "#ef6c00"), ("met", "#2e7d32"))
                          if r[k]],
                        title=f"Not in place: {who('gap')}\nPartially: {who('partial')}\n"
                              f"In place: {who('met')}",
                        style=f"display:flex;height:14px;border-radius:3px;overflow:hidden;"
                              f"min-width:120px;{_PRINT_EXACT}")
                    body.append(core_ui.tags.tr(
                        core_ui.tags.td(r["title"]),
                        core_ui.tags.td(tier_label.get(r["tier"], r["tier"]), style="white-space:nowrap;"),
                        core_ui.tags.td(_domain_name(r["domain"]), style="white-space:nowrap;"),
                        core_ui.tags.td(bar),
                        core_ui.tags.td(f"{r['gap']} ({r['gap'] / n * 100:.0f}%)", style="text-align:center;"),
                        core_ui.tags.td(f"{r['partial']} ({r['partial'] / n * 100:.0f}%)",
                                        style="text-align:center;"),
                        core_ui.tags.td(str(n), style="text-align:center;")))
                if not body:
                    return core_ui.p("✅ Every recommendation shown is fully in place at every facility.",
                                     style="color:#2e7d32;font-weight:600;")
                return core_ui.TagList(
                    core_ui.p("Recommendations ranked by the share of facilities where they are not "
                              "fully in place. Hover a bar to see which facilities.",
                              class_="text-muted small mb-1"),
                    core_ui.div(core_ui.tags.table(
                        core_ui.tags.thead(core_ui.tags.tr(
                            core_ui.tags.th("Recommendation"), core_ui.tags.th("Tier"),
                            core_ui.tags.th("Domain"), core_ui.tags.th("Network status"),
                            core_ui.tags.th("🔴 Not in place", style="text-align:center;"),
                            core_ui.tags.th("🟠 Partially", style="text-align:center;"),
                            core_ui.tags.th("Facilities assessed", style="text-align:center;"))),
                        core_ui.tags.tbody(*body),
                        class_="table table-sm align-middle", style="font-size:0.9em;"),
                        style="overflow-x:auto;"),
                    core_ui.tags.small(f"{n_done} recommendation(s) are fully in place at every facility "
                                       "and are not listed. Facilities where a recommendation is not "
                                       "applicable are not counted for it.",
                                       class_="text-muted d-block"))

            @render.download(label="⬇️ Common gaps (CSV)",
                             filename=lambda: f"gaset_common_gaps_{date.today().isoformat()}.csv")
            def mf_gaps_download():
                comp = mf_compiled()
                labels = mf_labels()
                tier_label = dict(comp["tiers"])
                buf = io.StringIO(); w = csv.writer(buf)
                w.writerow(["rec_id", "recommendation", "tier", "domain", "facilities_assessed",
                            "not_in_place", "partially_in_place", "in_place",
                            "pct_not_fully_in_place", "facilities_not_in_place",
                            "facilities_partially_in_place"])
                for r in network_gaps(comp):
                    who = lambda o: "; ".join(labels[f["key"]] for f in comp["facilities"]
                                              if f["outcomes"].get(r["id"]) == o)
                    w.writerow([r["id"], r["title"], tier_label.get(r["tier"], r["tier"]),
                                _domain_name(r["domain"]), r["n"], r["gap"], r["partial"], r["met"],
                                f"{r['pct_open']:.0f}", who("gap"), who("partial")])
                yield "﻿" + buf.getvalue()

    # ---------------- Tab 5: Diagnostics ----------------
    if SHOW_DIAGNOSTICS:
        with ui.nav_panel("🔧 Diagnostics", value = "diagnostics"):
            with ui.card():
                ui.card_header("🔧 AcroForm field map (diagnostic)")

                @render.download(label="⬇️ Download field map (CSV)", filename="gaset_field_dump.csv")
                def download_field_dump():
                    rows = field_dump.get()
                    buf = io.StringIO(); w = csv.writer(buf)
                    w.writerow(["file", "name", "type", "value", "states"])
                    for r in rows:
                        w.writerow([r.get("file", ""), r["name"], r["type"], r["value"], r["states"]])
                    yield buf.getvalue()

                @render.ui
                def field_dump_view():
                    rows = field_dump.get()
                    if not rows:
                        return core_ui.p("Upload a PDF to list its form fields.", class_="text-muted")
                    body = [core_ui.tags.tr(core_ui.tags.td(r.get("file", "")),
                                            core_ui.tags.td(r["name"]), core_ui.tags.td(r["type"]),
                                            core_ui.tags.td(r["value"]), core_ui.tags.td(r["states"]))
                            for r in rows]
                    return core_ui.tags.details(
                        core_ui.tags.summary(f"Show {len(rows)} fields"),
                        core_ui.tags.table(
                            core_ui.tags.thead(core_ui.tags.tr(
                                core_ui.tags.th("File"), core_ui.tags.th("Field name"),
                                core_ui.tags.th("Type"),
                                core_ui.tags.th("Value"), core_ui.tags.th("States"))),
                            core_ui.tags.tbody(*body),
                            class_="table table-sm table-striped", style="font-size:0.8em;"))


# ---------- Dynamic form (renders into the Assessment tab) ----------
@reactive.effect
def _render_dynamic_form():
    domains = parsed_domains.get()
    _ = reset_counter.get()
    cfg = LANGS[current_lang.get()]
    with reactive.isolate():
        defs = geo_defaults.get()                 # merged PDF answers (incl. conflict picks)
        six_c = (pdf_special.get() or {}).get("6C")
    ui.remove_ui(selector="#dynamic_form_container > *", multiple=True)
    if not domains:
        ui.insert_ui(core_ui.p(cfg["ui_upload_prompt"], class_="text-muted p-3"),
                     selector="#dynamic_form_container", where="beforeEnd")
        return
    for d in domains:
        items = []
        for q in d["questions"]:
            badge_id = f"badge_{q['id']}"
            label_html = core_ui.HTML(
                f'{q["text"]} <span id="{badge_id}" style="display:inline-block;margin-left:8px;'
                f'padding:2px 8px;border-radius:10px;background:#9e9e9e;color:white;font-size:0.80em;'
                f'font-weight:600;vertical-align:middle;">—</span>')
            if q["type"] == "radio6c":                # team leader (not scored; used by the plan)
                items.append(core_ui.input_radio_buttons(
                    q["id"], core_ui.HTML(
                        f'{q["text"]} <span style="display:inline-block;margin-left:8px;'
                        f'padding:2px 8px;border-radius:10px;background:#607d8b;color:white;'
                        f'font-size:0.80em;font-weight:600;vertical-align:middle;">'
                        f'not scored · used in action plan</span>'),
                    choices=q["options"], inline=True,
                    selected={True: "yes", False: "no"}.get(six_c, BLANK)))
                continue
            val = defs.get(q["number"])
            if q["type"] == "radio":
                default = val if val in ("yes", "partial", "no") else BLANK
                items.append(core_ui.input_radio_buttons(
                    q["id"], label_html, choices=q["options"], selected=default, inline=True))
            else:
                default = [str(v) for v in val] if isinstance(val, list) else []
                items.append(core_ui.input_checkbox_group(
                    q["id"], label_html, choices=q["options"], selected=default, width="100%"))
        col = SERIES_COLORS.get(d.get("num"), "#455a64")     # same domain colours as Trends charts
        header = core_ui.card_header(
            d["name"], style=f"background:{col}1f;border-left:6px solid {col};"
                             f"font-weight:700;{_PRINT_EXACT}")
        ui.insert_ui(core_ui.card(header, *items),
                     selector="#dynamic_form_container", where="beforeEnd")
