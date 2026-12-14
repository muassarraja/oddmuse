(() => {
  "use strict";

  // --- Theme toggle ---
  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");

  function setTheme(theme) {
    root.setAttribute("data-theme", theme);
    localStorage.setItem("oddmuse-theme", theme);
    if (themeBtn) {
      themeBtn.textContent = theme === "dark" ? "Light" : "Dark";
      themeBtn.setAttribute("aria-label", `Switch to ${theme === "dark" ? "light" : "dark"} mode`);
    }
  }

  const savedTheme = localStorage.getItem("oddmuse-theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  setTheme(savedTheme || (prefersDark ? "dark" : "light"));

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      setTheme(next);
    });
  }

  // --- Mobile sidebar drawer ---
  const menuBtn = document.getElementById("mobile-menu-btn");
  const sidebar = document.getElementById("sidebar");
  if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", () => {
      sidebar.classList.toggle("open");
    });
    document.addEventListener("click", (e) => {
      if (sidebar.classList.contains("open") && !sidebar.contains(e.target) && !menuBtn.contains(e.target)) {
        sidebar.classList.remove("open");
      }
    });
  }

  // --- Instant search dropdown + keyboard shortcut (/ or Cmd/Ctrl+K) ---
  const searchInput = document.getElementById("global-search");
  const dropdown = document.getElementById("search-dropdown");
  let searchTimer = null;

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA" || (e.target && e.target.isContentEditable);
    if (((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") || (!inInput && e.key === "/")) {
      if (searchInput) {
        e.preventDefault();
        searchInput.focus();
        searchInput.select();
      }
    } else if (e.key === "Escape") {
      if (dropdown) dropdown.classList.remove("open");
      const modal = document.getElementById("new-page-modal");
      if (modal) modal.classList.remove("open");
    }
  });

  if (searchInput && dropdown) {
    searchInput.addEventListener("input", () => {
      const q = searchInput.value.trim();
      clearTimeout(searchTimer);
      if (!q) {
        dropdown.classList.remove("open");
        dropdown.innerHTML = "";
        return;
      }
      searchTimer = setTimeout(async () => {
        try {
          const resp = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
          if (!resp.ok) return;
          const data = await resp.json();
          if (!data.results || data.results.length === 0) {
            dropdown.innerHTML = `<div class="sd-empty">No pages match "${escapeHtml(q)}". Press Enter for full search.</div>`;
          } else {
            dropdown.innerHTML = data.results
              .slice(0, 8)
              .map(
                (r) =>
                  `<a href="${r.url}"><div class="sd-title">${escapeHtml(r.title)}</div>` +
                  (r.snippet ? `<div class="sd-snippet">${escapeHtml(r.snippet)}</div>` : "") +
                  `</a>`
              )
              .join("");
          }
          dropdown.classList.add("open");
        } catch (_) {
          // Ignore transient network errors
        }
      }, 180);
    });

    document.addEventListener("click", (e) => {
      if (!dropdown.contains(e.target) && e.target !== searchInput) {
        dropdown.classList.remove("open");
      }
    });
  }

  // --- New Page Modal ---
  const newPageBtn = document.getElementById("new-page-btn");
  const modal = document.getElementById("new-page-modal");
  const modalCancel = document.getElementById("new-page-cancel");
  const modalForm = document.getElementById("new-page-form");
  const modalInput = document.getElementById("new-page-title");

  if (newPageBtn && modal && modalForm && modalInput) {
    newPageBtn.addEventListener("click", () => {
      modal.classList.add("open");
      setTimeout(() => modalInput.focus(), 30);
    });
    if (modalCancel) {
      modalCancel.addEventListener("click", () => modal.classList.remove("open"));
    }
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.classList.remove("open");
    });
    modalForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const raw = modalInput.value.trim();
      if (!raw) return;
      const script = modalForm.getAttribute("data-script") || "/wiki";
      window.location.href = `${script}?action=edit;id=${encodeURIComponent(raw.replace(/\s+/g, "_"))}`;
    });
  }

  // --- Live Preview & Toolbar for Editor ---
  const editorTextarea = document.getElementById("editor-textarea");
  const livePreview = document.getElementById("live-preview-body");
  const editForm = document.getElementById("wiki-edit-form");

  if (editorTextarea && livePreview) {
    const pageId = editorTextarea.getAttribute("data-page-id") || "";
    let previewTimer = null;

    async function refreshPreview() {
      try {
        const resp = await fetch("/api/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: editorTextarea.value, page_id: pageId }),
        });
        if (!resp.ok) return;
        const data = await resp.json();
        livePreview.innerHTML = data.html || '<p style="color:var(--text-subtle)">Start typing to see a live preview...</p>';
      } catch (_) {
        // Ignore transient network errors
      }
    }

    refreshPreview();
    editorTextarea.addEventListener("input", () => {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(refreshPreview, 220);
    });

    function wrapSelection(before, after, placeholder) {
      const start = editorTextarea.selectionStart;
      const end = editorTextarea.selectionEnd;
      const selected = editorTextarea.value.slice(start, end) || placeholder;
      editorTextarea.setRangeText(`${before}${selected}${after}`, start, end, "select");
      editorTextarea.focus();
      refreshPreview();
    }

    document.querySelectorAll("[data-md-action]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const act = btn.getAttribute("data-md-action");
        if (act === "bold") wrapSelection("**", "**", "bold text");
        else if (act === "italic") wrapSelection("*", "*", "italic text");
        else if (act === "h2") wrapSelection("\n== ", " ==\n", "Section Heading");
        else if (act === "link") wrapSelection("[[", "]]", "Page Name");
        else if (act === "code") wrapSelection("`", "`", "code");
        else if (act === "codeblock") wrapSelection("\n```python\n", "\n```\n", "# code here");
        else if (act === "list") wrapSelection("\n* ", "\n", "List item");
        else if (act === "quote") wrapSelection("\n> ", "\n", "Quoted text");
      });
    });

    editorTextarea.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (editForm) editForm.submit();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "b") {
        e.preventDefault();
        wrapSelection("**", "**", "bold text");
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "i") {
        e.preventDefault();
        wrapSelection("*", "*", "italic text");
      }
    });
  }

  function escapeHtml(str) {
    return str
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
})();
