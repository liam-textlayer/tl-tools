/* Review browser: shows the rendered Markdown with comment threads, and the source with live word
   changes on demand.
   Drafts stay on the server until Send; polling never replaces what the person is typing or selecting. */
(function () {
  "use strict";

  var POLL_MILLISECONDS = 1200;
  var SESSION_POLL_MILLISECONDS = 3000;
  var QUOTE_PREVIEW_CHARS = 240;
  var PICKER_POLL_MILLISECONDS = 3000;

  var state = {
    data: null,
    token: null,
    selection: null,
    composing: false,
    showChanges: false,
    showRemoved: true,
    showResolved: false,
    texts: {},
    pointerDown: false,
    waiting: null,
    focusedThread: null,
    plainCodeBlocks: {},
    viewer: { open: false, threadId: null, index: 0 },
    area: "page",
    marker: { page: null, threads: null, session: null },
    selectionAnchor: null,
    commentFromMarks: false,
  };

  var $ = function (id) { return document.getElementById(id); };
  var docEl = $("doc");
  var threadsEl = $("threads");
  var resolvedPanelEl = $("resolved-panel");
  var resolvedListEl = $("resolved-list");
  var commentButton = $("comment-button");

  function el(tag, props) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) {
      var value = props[key];
      if (key === "class") {
        node.className = value;
      } else if (key === "text") {
        node.textContent = value;
      } else if (key.indexOf("on") === 0) {
        node.addEventListener(key.slice(2), value);
      } else {
        node.setAttribute(key, value);
      }
    });
    for (var index = 2; index < arguments.length; index++) {
      if (arguments[index] !== null && arguments[index] !== undefined) {
        node.append(arguments[index]);
      }
    }
    return node;
  }

  var bannerConditions = { unreachable: null, actionError: null, stopped: false, ended: false };
  var bannerShown = "";

  function updateBanner(changes) {
    Object.assign(bannerConditions, changes);
    var content = Segments.bannerContent(bannerConditions);
    var signature = JSON.stringify(content);
    // Rewritten only on a change, so a screen reader does not announce it again on every poll.
    if (signature === bannerShown) {
      return;
    }
    bannerShown = signature;
    var banner = $("banner");
    banner.hidden = !content.lines.length;
    banner.replaceChildren.apply(banner, content.lines.map(function (line) { return el("div", { text: line }); }));
    banner.className = content.error ? "error" : "";
  }

  /* ---- server calls ------------------------------------------------------------ */

  var PAGE_ADDRESS = /^\/s\/([^/]+)\/(.*)$/.exec(location.pathname);
  var PAGE_ID = PAGE_ADDRESS[1];
  var DOCUMENT_PATH = decodeURIComponent(PAGE_ADDRESS[2]);
  var PAGE_PREFIX = "/s/" + PAGE_ID;
  var APP_ROUTE_PREFIX = PAGE_PREFIX + "/_idea-review";
  var DOCUMENT_QUERY = "doc=" + encodeURIComponent(DOCUMENT_PATH);
  var TAB_ID = Math.random().toString(36).slice(2) + Date.now().toString(36);

  function post(path, body) {
    return fetch(APP_ROUTE_PREFIX + path + "?" + DOCUMENT_QUERY, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          throw new Error(payload.error.message);
        }
        return payload;
      });
  }

  function act(path, body, after) {
    return post(path, body)
      .then(function (payload) {
        updateBanner({ actionError: null });
        if (after) {
          after(payload);
        }
        return refresh(true);
      })
      .catch(function (error) {
        updateBanner({ actionError: error.message });
        return refresh(true);
      });
  }

  function refresh(force) {
    var since = force || !state.token ? "" : "&since=" + encodeURIComponent(state.token);
    return fetch(APP_ROUTE_PREFIX + "/api/state?" + DOCUMENT_QUERY + "&tab=" + TAB_ID + since)
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          throw new Error(payload.error.message);
        }
        if (bannerConditions.unreachable) {
          updateBanner({ unreachable: null, actionError: null });
          state.token = null;
          return;
        }
        if (payload.unchanged) {
          return;
        }
        state.token = payload.token;
        if (state.pointerDown) {
          state.waiting = payload;
        } else {
          apply(payload);
        }
      })
      .catch(function (error) {
        updateBanner({ unreachable: "Cannot reach the review server: " + error.message });
      });
  }

  function poll() {
    refresh(false).then(function () { setTimeout(poll, POLL_MILLISECONDS); });
  }

  window.addEventListener("pagehide", function () {
    fetch(APP_ROUTE_PREFIX + "/api/tab-closed", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tab: TAB_ID }),
      keepalive: true,
    }).catch(function () {});
  });

  /* A page brought back from the back/forward cache reports itself open again at once. */
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      refresh(false);
    }
  });

  /* ---- offsets between the page and the file ----------------------------------- */

  function markerSpans() {
    return Array.prototype.slice.call(docEl.querySelectorAll("[data-start],[data-at]"));
  }

  function spanStart(span) {
    return span.dataset.at !== undefined ? Number(span.dataset.at) : Number(span.dataset.start);
  }

  function spanEnd(span) {
    if (span.dataset.end !== undefined) {
      return Number(span.dataset.end);
    }
    return span.dataset.at !== undefined ? Number(span.dataset.at) : Number(span.dataset.start) + span.textContent.length;
  }

  function pointToOffset(node, offset, isEnd) {
    if (node.nodeType === Node.TEXT_NODE) {
      var span = node.parentElement && node.parentElement.closest("[data-start],[data-at]");
      if (!span || !docEl.contains(span)) {
        return null;
      }
      if (span.dataset.atomic !== undefined) {
        return isEnd ? spanEnd(span) : spanStart(span);
      }
      if (span.dataset.end !== undefined) {
        return offset === 0 ? spanStart(span) : spanEnd(span);
      }
      return span.dataset.at !== undefined ? Number(span.dataset.at) : Number(span.dataset.start) + offset;
    }
    var spans = markerSpans();
    var range = document.createRange();
    for (var index = 0; index < spans.length; index++) {
      range.selectNodeContents(spans[index]);
      var where = range.comparePoint(node, offset);
      if (where < 0) {
        return isEnd && index > 0 ? spanEnd(spans[index - 1]) : spanStart(spans[index]);
      }
      if (where === 0 && spans[index].dataset.atomic !== undefined) {
        return isEnd ? spanEnd(spans[index]) : spanStart(spans[index]);
      }
      if (where === 0) {
        return offset === 0 ? spanStart(spans[index]) : spanEnd(spans[index]);
      }
    }
    return spans.length ? spanEnd(spans[spans.length - 1]) : null;
  }

  function offsetToPoint(offset) {
    var spans = markerSpans().filter(function (span) { return span.dataset.start !== undefined; });
    for (var index = 0; index < spans.length; index++) {
      if (offset >= spanStart(spans[index]) && offset <= spanEnd(spans[index])) {
        if (spans[index].dataset.atomic !== undefined) {
          var siblings = Array.prototype.indexOf.call(spans[index].parentNode.childNodes, spans[index]);
          return { node: spans[index].parentNode, offset: offset > spanStart(spans[index]) ? siblings + 1 : siblings };
        }
        var inside = spans[index].dataset.end !== undefined ? (offset > spanStart(spans[index]) ? spans[index].textContent.length : 0) : offset - spanStart(spans[index]);
        return { node: spans[index].firstChild, offset: inside };
      }
    }
    return null;
  }

  function fileContent() {
    return state.data && state.data.file.ok ? state.data.file.content : "";
  }

  function inColoredCode(node) {
    var element = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    return !!element && !!element.closest(".code-colored");
  }

  function readDocumentSelection() {
    var selection = window.getSelection();
    if (!selection.rangeCount) {
      return null;
    }
    var range = selection.getRangeAt(0);
    if (selection.isCollapsed || !docEl.contains(range.startContainer) || !docEl.contains(range.endContainer)) {
      return null;
    }
    if (inColoredCode(range.startContainer) || inColoredCode(range.endContainer)) {
      return null;
    }
    var start = pointToOffset(range.startContainer, range.startOffset);
    var end = pointToOffset(range.endContainer, range.endOffset, true);
    var content = fileContent();
    if (start === null || end === null || start >= end || !content.slice(start, end).trim()) {
      return null;
    }
    return { start: start, end: end, quote: content.slice(start, end), rect: range.getBoundingClientRect() };
  }

  function onSelectionChange() {
    var selection = window.getSelection();
    var captured = readDocumentSelection();
    if (captured) {
      state.selection = { start: captured.start, end: captured.end, quote: captured.quote };
    } else if (!state.composing && selection.isCollapsed && selection.anchorNode && docEl.contains(selection.anchorNode)) {
      state.selection = null;
    }
    placeCommentButton(captured);
  }

  function placeCommentButton(captured) {
    var visible = !!captured && !state.composing && state.data && state.data.session.state === "active";
    commentButton.hidden = !visible;
    if (visible) {
      var left = Math.min(Math.max(8, captured.rect.right), window.innerWidth - 100);
      var top = Math.min(captured.rect.bottom + 6, window.innerHeight - 44);
      commentButton.style.left = left + "px";
      commentButton.style.top = Math.max(8, top) + "px";
    }
  }

  /* ---- rendering ---------------------------------------------------------------- */

  function threadMarks(threads) {
    var marks = [];
    threads.forEach(function (thread) {
      var position = thread.position;
      if (position.state !== "current" || (thread.status === "resolved" && !state.showResolved)) {
        return;
      }
      var cls = "thread";
      cls += thread.status === "resolved" ? " resolved" : "";
      cls += thread.pending ? " pending" : "";
      cls += thread.id === state.focusedThread ? " focused" : "";
      marks.push({ start: position.start, end: position.end, cls: cls, thread: thread.id });
    });
    if (state.composing && state.selection) {
      marks.push({ start: state.selection.start, end: state.selection.end, cls: "selection" });
    }
    return marks;
  }

  function textSpan(piece, content) {
    var classes = piece.marks.map(function (mark) { return mark.cls; }).join(" ");
    var ids = piece.marks.filter(function (mark) { return mark.thread; }).map(function (mark) { return mark.thread; });
    var span = el("span", { class: classes, "data-start": String(piece.start) });
    span.textContent = content.slice(piece.start, piece.end);
    if (ids.length) {
      span.setAttribute("data-threads", ids.join(" "));
    }
    return span;
  }

  function appendRun(parent, run, context) {
    var range = { start: run.start, end: run.start + run.text.length };
    Segments.buildPieces(range, context.marks, []).forEach(function (piece) {
      parent.append(textSpan(piece, context.content));
    });
  }

  /* A character reference shows its decoded character; the span carries the reference's whole source
     range, so selection edges before and after the glyph map to its start and end. */
  function appendDecoded(parent, node, context) {
    var marks = context.marks.filter(function (mark) { return mark.start < node.end && mark.end > node.start; });
    var ids = marks.filter(function (mark) { return mark.thread; }).map(function (mark) { return mark.thread; });
    var span = el("span", {
      class: marks.map(function (mark) { return mark.cls; }).join(" "),
      "data-start": String(node.start),
      "data-end": String(node.end),
      text: node.text,
    });
    if (ids.length) {
      span.setAttribute("data-threads", ids.join(" "));
    }
    parent.append(span);
  }

  /* An equation is one atomic span covering its whole source range, so any selection touching it
     maps to that full range. */
  function equationElement(node, context) {
    var marks = context.marks.filter(function (mark) { return mark.start < node.end && mark.end > node.start; });
    var ids = marks.filter(function (mark) { return mark.thread; }).map(function (mark) { return mark.thread; });
    var classes = ["math", node.display ? "math-block" : "math-inline"].concat(marks.map(function (mark) { return mark.cls; }));
    var element = el(node.display ? "div" : "span", {
      class: classes.join(" "),
      "data-start": String(node.start),
      "data-end": String(node.end),
      "data-atomic": "",
    });
    if (node.html === null) {
      element.textContent = node.source;
    } else {
      element.innerHTML = node.html;
    }
    if (ids.length) {
      element.setAttribute("data-threads", ids.join(" "));
    }
    return element;
  }

  function appendInline(parent, nodes, context) {
    nodes.forEach(function (node) {
      if (node.type === "math") {
        parent.append(equationElement(node, context));
        return;
      }
      if (node.type === "text") {
        appendRun(parent, node, context);
        return;
      }
      if (node.type === "decoded") {
        appendDecoded(parent, node, context);
        return;
      }
      if (node.type === "break") {
        parent.append(el("br"));
        return;
      }
      var tag = { code: "code", em: "em", strong: "strong", del: "del", footnoteRef: "sup", link: "span" }[node.type];
      var props = node.type === "link" ? { class: node.image ? "link image" : "link", title: node.href } : {};
      var target = node.type === "link" && !node.image ? Markdown.linkAttributes(underPage(node.href), location.href) : null;
      if (target) {
        tag = "a";
        props = { class: "link", href: target.href, target: target.target, rel: target.rel, title: node.href, draggable: "false" };
      }
      var wrapper = el(tag, props);
      appendInline(wrapper, node.children, context);
      parent.append(wrapper);
    });
  }

  /* A link starting at the root of the reviewed folder stays under this page's address. */
  function underPage(href) {
    return /^\/(?!\/)/.test(href || "") ? PAGE_PREFIX + href : href;
  }

  function appendTableRow(parent, cells, align, cellTag, context) {
    var row = el("tr");
    cells.forEach(function (cell, index) {
      var entry = el(cellTag);
      if (align[index]) {
        entry.style.textAlign = align[index];
      }
      appendInline(entry, cell.children, context);
      row.append(entry);
    });
    parent.append(row);
  }

  function appendTable(parent, block, context) {
    var table = el("table");
    var head = el("thead");
    appendTableRow(head, block.head, block.align, "th", context);
    var body = el("tbody");
    block.rows.forEach(function (cells) {
      appendTableRow(body, cells, block.align, "td", context);
    });
    table.append(head, body);
    var scroller = el("div", { class: "table-scroll" });
    scroller.append(table);
    parent.append(scroller);
  }

  function appendFootnoteDefinition(parent, block, context) {
    var note = el("div", { class: "footnote", "data-label": block.label });
    appendBlocks(note, block.blocks, context);
    parent.append(note);
  }

  function iframeElement(block) {
    var path = block.src.split("/").map(encodeURIComponent).join("/");
    return el("iframe", { class: "embedded-page", src: APP_ROUTE_PREFIX + "/files/" + path + "?" + DOCUMENT_QUERY, sandbox: "allow-scripts", height: String(block.height) });
  }

  function appendBlocks(parent, blocks, context) {
    blocks.forEach(function (block) {
      if (block.type === "heading") {
        var heading = el("h" + block.level);
        appendInline(heading, block.children, context);
        parent.append(heading);
      } else if (block.type === "paragraph") {
        var paragraph = el("p");
        appendInline(paragraph, block.children, context);
        parent.append(paragraph);
      } else if (block.type === "quote") {
        var quote = el("blockquote");
        appendBlocks(quote, block.blocks, context);
        parent.append(quote);
      } else if (block.type === "list") {
        var list = el(block.ordered ? "ol" : "ul");
        if (block.ordered && block.start !== 1) {
          list.setAttribute("start", String(block.start));
        }
        block.items.forEach(function (item) {
          var entry = el("li");
          if (item.checked !== undefined) {
            entry.className = "task";
            var box = el("input", { type: "checkbox", disabled: "" });
            box.checked = item.checked;
            entry.append(box);
          }
          appendBlocks(entry, item.blocks, context);
          list.append(entry);
        });
        parent.append(list);
      } else if (block.type === "math") {
        parent.append(equationElement(block, context));
      } else if (block.type === "iframe") {
        parent.append(iframeElement(block));
      } else if (block.type === "table") {
        appendTable(parent, block, context);
      } else if (block.type === "footnoteDefinition") {
        appendFootnoteDefinition(parent, block, context);
      } else if (block.type === "code") {
        appendCodeBlock(parent, block, context);
      } else {
        parent.append(el("hr"));
      }
    });
  }

  function plainCodeView(block, context) {
    var pre = el("pre", { class: "code-plain" });
    block.lines.forEach(function (line) {
      var row = el("div", { class: "code-line" });
      appendRun(row, { start: line.start, text: line.text }, context);
      pre.append(row);
    });
    return pre;
  }

  function codeBlockHasMark(block, context) {
    var last = block.lines[block.lines.length - 1];
    var end = last.start + last.text.length;
    return context.marks.some(function (mark) { return mark.start <= end && mark.end >= block.lines[0].start; });
  }

  /* A block Prism can colour shows the read-only coloured view by default, or the plain
     selectable view when the person chose it or a comment thread sits inside the block. The choice
     is remembered by the block's source offset so it survives re-rendering. */
  function appendCodeBlock(parent, block, context) {
    var plain = plainCodeView(block, context);
    if (block.highlightedHtml === null || block.highlightedHtml === undefined || !block.lines.length) {
      parent.append(plain);
      return;
    }
    var key = block.lines[0].start;
    var chosen = state.plainCodeBlocks[key];
    var showPlain = chosen !== undefined ? chosen : codeBlockHasMark(block, context);
    var colored = el("pre", { class: "code-colored language-" + block.language.toLowerCase() });
    colored.innerHTML = block.highlightedHtml;
    colored.hidden = showPlain;
    plain.hidden = !showPlain;
    var toggle = el("button", { class: "code-toggle", type: "button", "data-command": "code-mode", text: showPlain ? "Done" : "Comment" });
    parent.append(el("div", { class: "code-block", "data-key-line": String(key) }, colored, plain, toggle));
  }

  /* Switches a code block between its coloured view and the view that takes comments. */
  function toggleCodeBlock(block) {
    var colored = block.querySelector(".code-colored");
    var nowPlain = !colored.hidden;
    state.plainCodeBlocks[block.dataset.keyLine] = nowPlain;
    colored.hidden = nowPlain;
    block.querySelector(".code-plain").hidden = !nowPlain;
    block.querySelector(".code-toggle").textContent = nowPlain ? "Done" : "Comment";
  }

  var STATUS_PAGE_FILE = "STATUS.md";
  var NEEDS_INPUT_HEADING = "Needs your input";
  var RIGHT_NOW_HEADING = "Right now";
  var DISMISSED_KEY_PREFIX = "idea-review.statusItemDismissed:";

  var STATUS_COLLAPSED_KEY_PREFIX = "idea-review.statusBoxCollapsed:";

  function statusBoxStorageKey(heading) {
    return STATUS_COLLAPSED_KEY_PREFIX + PAGE_ID + ":" + DOCUMENT_PATH + ":" + heading;
  }

  function loadStatusBoxCollapsed(heading) {
    try {
      return window.localStorage.getItem(statusBoxStorageKey(heading)) === "true";
    } catch (error) {
      return false;
    }
  }

  function saveStatusBoxCollapsed(heading, collapsed) {
    try {
      if (collapsed) {
        window.localStorage.setItem(statusBoxStorageKey(heading), "true");
      } else {
        window.localStorage.removeItem(statusBoxStorageKey(heading));
      }
    } catch (error) {
      /* storage unavailable: the state lasts for this page only */
    }
  }

  /* Shows a box whole or collapsed to its heading row, and labels its chevron to match. */
  function showStatusBox(section, collapsed) {
    var toggle = section.querySelector(".status-box-toggle");
    section.classList.toggle("collapsed", collapsed);
    toggle.textContent = collapsed ? "\u25B8" : "\u25BE";
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.setAttribute("aria-label", (collapsed ? "Expand section: " : "Collapse section: ") + section.dataset.heading);
  }

  /* Adds the chevron button that collapses a box. The collapsed state is remembered per page file and
     heading text, so it survives every re-render of the document. */
  function addStatusBoxToggle(section, heading) {
    var toggle = el("button", { class: "status-box-toggle", type: "button", "data-command": "fold-box" });
    toggle.addEventListener("mousedown", function (event) { event.preventDefault(); });
    section.dataset.heading = heading;
    section.append(toggle);
    showStatusBox(section, loadStatusBoxCollapsed(heading));
  }

  function toggleStatusBox(section) {
    var collapsed = !section.classList.contains("collapsed");
    showStatusBox(section, collapsed);
    saveStatusBoxCollapsed(section.dataset.heading, collapsed);
  }

  function statusItemDismissedKey(heading) {
    return DISMISSED_KEY_PREFIX + PAGE_ID + ":" + DOCUMENT_PATH + ":" + heading;
  }

  function isStatusItemDismissed(heading) {
    try {
      return window.localStorage.getItem(statusItemDismissedKey(heading)) === "true";
    } catch (error) {
      return false;
    }
  }

  function saveStatusItemDismissed(heading) {
    try {
      window.localStorage.setItem(statusItemDismissedKey(heading), "true");
    } catch (error) {
      /* storage unavailable: the item stays hidden for this render only */
    }
  }

  function addStatusItemDismiss(item, heading) {
    var button = el("button", {
      class: "status-item-dismiss",
      type: "button",
      "data-command": "dismiss-item",
      text: "\u00D7",
      "aria-label": "Dismiss: " + heading,
      title: "Dismiss",
    });
    button.addEventListener("mousedown", function (event) { event.preventDefault(); });
    item.dataset.heading = heading;
    item.append(button);
  }

  /* Files a general draft comment saying the item was dismissed, and only once the server accepts that
     comment is the item hidden and remembered. */
  function dismissStatusItem(item) {
    var button = item.querySelector(".status-item-dismiss");
    var heading = item.dataset.heading;
    button.disabled = true;
    post("/api/general-threads", { body: "Dismissed: " + heading })
      .then(function () {
        updateBanner({ actionError: null });
        saveStatusItemDismissed(heading);
        item.hidden = true;
        return refresh(true);
      })
      .catch(function (error) {
        button.disabled = false;
        updateBanner({ actionError: error.message });
      });
  }

  /* Renders a box's blocks with each level-3 heading and the blocks up to the next one wrapped as a
     dismissable item. Blocks before the first level-3 heading are rendered as they are. */
  function appendDismissableItems(parent, group, context) {
    var current = null;
    var leading = [];
    function flush() {
      if (!current) {
        return;
      }
      var item = el("div", { class: "status-item" });
      appendBlocks(item, current, context);
      var heading = item.firstElementChild.textContent.trim();
      item.hidden = isStatusItemDismissed(heading);
      addStatusItemDismiss(item, heading);
      parent.append(item);
      current = null;
    }
    group.forEach(function (block) {
      if (block.type === "heading" && block.level === 3) {
        if (leading.length) {
          appendBlocks(parent, leading, context);
          leading = [];
        }
        flush();
        current = [block];
      } else if (current) {
        current.push(block);
      } else {
        leading.push(block);
      }
    });
    if (leading.length) {
      appendBlocks(parent, leading, context);
    }
    flush();
  }

  /* Puts each level-2 heading and the blocks that follow it in their own box. The box for the
     questions section is marked as waiting on the person when it holds a level-3 question, and as
     idle otherwise. Rendering the same blocks inside the boxes leaves every source offset intact. */
  function appendStatusSections(parent, blocks, context) {
    var groups = [];
    blocks.forEach(function (block) {
      if (block.type === "heading" && block.level === 2) {
        groups.push([block]);
      } else if (groups.length) {
        groups[groups.length - 1].push(block);
      } else {
        appendBlocks(parent, [block], context);
      }
    });
    groups.forEach(function (group) {
      var section = el("section", { class: "status-box" });
      appendBlocks(section, [group[0]], context);
      var headingText = section.firstElementChild.textContent.trim();
      if (headingText === RIGHT_NOW_HEADING) {
        appendDismissableItems(section, group.slice(1), context);
      } else {
        appendBlocks(section, group.slice(1), context);
      }
      addStatusBoxToggle(section, headingText);
      if (headingText === NEEDS_INPUT_HEADING) {
        var hasQuestion = group.some(function (block) { return block.type === "heading" && block.level === 3; });
        section.classList.add(hasQuestion ? "needs-input" : "idle");
      }
      parent.append(section);
    });
  }

  /* Footnote definitions are gathered into one section after the body. */
  function appendDocumentBlocks(parent, blocks, context) {
    var body = blocks.filter(function (block) { return block.type !== "footnoteDefinition"; });
    if (context.statusPage) {
      appendStatusSections(parent, body, context);
    } else {
      appendBlocks(parent, body, context);
    }
    var notes = blocks.filter(function (block) { return block.type === "footnoteDefinition"; });
    if (notes.length) {
      var section = el("section", { class: "footnotes" });
      appendBlocks(section, notes, context);
      parent.append(section);
    }
  }

  function renderDocument(data) {
    docEl.replaceChildren();
    docEl.className = state.showChanges ? "source" : "rendered";
    docEl.setAttribute("aria-label", state.showChanges ? "Document (Markdown source with changes)" : "Document");
    if (!data.file.ok) {
      docEl.append(el("p", { class: "file-error", text: "The file cannot be read right now: " + data.file.error.message }));
      return;
    }
    if (!state.showChanges) {
      var context = { content: data.file.content, marks: threadMarks(data.threads), statusPage: data.session.file === STATUS_PAGE_FILE };
      var fragment = document.createDocumentFragment();
      try {
        appendDocumentBlocks(fragment, Markdown.parse(context.content), context);
      } catch (error) {
        docEl.append(el("p", { class: "file-error", text: error.message }));
        return;
      }
      docEl.append(fragment);
      highlightLineAnchor();
      return;
    }
    var content = data.file.content;
    var lines = Segments.splitLines(content);
    var kinds = Markdown.lineKinds(lines.map(function (line) { return line.text; }));
    var changes = Segments.markUnitsChanged(Segments.changesFromSegments(data.diff ? data.diff.segments : []), equationRanges(content));
    var lastEnd = lines[lines.length - 1].end;
    var removed = state.showRemoved
      ? changes.removed.map(function (item) { return { at: Math.min(item.at, lastEnd), text: item.text }; })
      : [];
    var marks = changes.added.map(function (range) { return { start: range.start, end: range.end, cls: "added" }; });
    marks = marks.concat(threadMarks(data.threads));
    var sourceFragment = document.createDocumentFragment();
    lines.forEach(function (line, index) {
      var row = el("div", { class: "line " + kinds[index], "data-line": String(index + 1) });
      Segments.buildPieces(line, marks, removed).forEach(function (piece) {
        if (piece.type === "removed") {
          row.append(el("del", { class: "removed", "data-at": String(piece.at), text: piece.text }));
          return;
        }
        row.append(textSpan(piece, content));
      });
      sourceFragment.append(row);
    });
    docEl.append(sourceFragment);
  }

  /* ---- line anchors (#L5, #L3-L7) ------------------------------------------------ */

  var anchorLines = Segments.parseLineFragment(location.hash);
  var anchorScrollPending = anchorLines !== null;

  function clearLineAnchor() {
    Array.prototype.forEach.call(docEl.querySelectorAll(".line-target"), function (node) {
      node.classList.remove("line-target");
    });
  }

  /* Marks the rendered text of the anchored source lines and scrolls to it once per anchor. */
  function highlightLineAnchor() {
    clearLineAnchor();
    if (!anchorLines || !state.data || !state.data.file.ok || state.showChanges) {
      return;
    }
    var content = state.data.file.content;
    var lines = Segments.splitLines(content);
    if (anchorLines.end > lines.length) {
      anchorScrollPending = false;
      return;
    }
    var from = lines[anchorLines.start - 1].start;
    var to = lines[anchorLines.end - 1].end;
    var blocks;
    try {
      blocks = Markdown.blocksOnLines(content, anchorLines.start, anchorLines.end);
    } catch (error) {
      return;
    }
    var marked = markerSpans().filter(function (span) {
      var start = spanStart(span);
      var end = spanEnd(span);
      return start < to && end > from && blocks.some(function (block) { return start < block.end && end > block.start; });
    });
    marked.forEach(function (span) { span.classList.add("line-target"); });
    if (anchorScrollPending && marked.length) {
      anchorScrollPending = false;
      marked[0].scrollIntoView({ block: "center" });
    }
  }

  window.addEventListener("hashchange", function () {
    anchorLines = Segments.parseLineFragment(location.hash);
    anchorScrollPending = anchorLines !== null;
    highlightLineAnchor();
  });

  function equationRanges(content) {
    try {
      return Markdown.equationRanges(content);
    } catch (error) {
      return [];
    }
  }

  function describePosition(thread) {
    var position = thread.position;
    if (position.state === "general") {
      return "general";
    }
    if (position.state === "current" && !state.showChanges) {
      return "";
    }
    if (position.state === "outdated") {
      return "outdated (" + position.reason + ") — was lines " + position.original.start_line + "–" + position.original.end_line;
    }
    if (position.state === "unknown") {
      return "position unknown";
    }
    var label = "lines " + position.start_line + "–" + position.end_line;
    return position.moved ? label + " (moved)" : label;
  }

  function textArea(key, placeholder, submit) {
    var area = el("textarea", { rows: "3", placeholder: placeholder, "data-key": key, "aria-label": placeholder });
    area.value = state.texts[key] || "";
    area.addEventListener("input", function () { state.texts[key] = area.value; });
    area.submitDraft = submit;
    return area;
  }

  function renderMessage(message) {
    var meta = el("div", { class: "meta" }, el("strong", { text: message.author === "agent" ? "Agent" : "You" }));
    if (message.state === "draft") {
      meta.append(el("span", { class: "badge draft", text: "Draft · only you can see this" }));
      meta.append(el("button", { type: "button", class: "link", "data-command": "delete-draft", text: "Delete" }));
    }
    return el("div", { class: "message " + message.author, "data-message": String(message.id) }, meta, el("p", { class: "body", text: message.body }));
  }

  function renderThread(thread, active) {
    var badges = el("div", { class: "meta" }, el("span", { text: "#" + thread.id + (describePosition(thread) ? " · " + describePosition(thread) : "") }));
    if (thread.pending) {
      badges.append(el("span", { class: "badge pending", text: "Waiting for agent" }));
    }
    if (thread.status === "resolved") {
      badges.append(el("span", { class: "badge", text: "Resolved" }));
    }
    var card = el(
      "article",
      { class: "thread-card" + (thread.id === state.focusedThread ? " focused" : ""), "data-thread": String(thread.id), tabindex: "-1" },
      badges
    );
    if (!thread.general) {
      var quote = thread.quote.length > QUOTE_PREVIEW_CHARS ? thread.quote.slice(0, QUOTE_PREVIEW_CHARS) + "…" : thread.quote;
      card.append(el("blockquote", { text: quote, onclick: function () { runCommand("show-thread", { origin: this }); } }));
    }
    thread.messages.forEach(function (message) { card.append(renderMessage(message)); });
    if (active) {
      var key = "reply:" + thread.id;
      var area;
      var submitReply = function () {
        if (!area.value.trim()) {
          return;
        }
        return act("/api/threads/" + thread.id + "/messages", { body: area.value }, function () { delete state.texts[key]; });
      };
      area = textArea(key, "Reply", submitReply);
      card.append(
        area,
        el(
          "div",
          { class: "row" },
          el("button", { type: "button", class: "primary", "data-command": "save-draft", text: "Add reply draft" }),
          el("button", {
            type: "button",
            class: thread.status === "resolved" ? "" : "resolve",
            "data-command": "resolve-thread",
            text: thread.status === "resolved" ? "Reopen" : "Resolve",
          })
        )
      );
    }
    return card;
  }

  function renderComposer() {
    var selection = state.selection;
    var preview = selection.quote.length > QUOTE_PREVIEW_CHARS ? selection.quote.slice(0, QUOTE_PREVIEW_CHARS) + "…" : selection.quote;
    var area;
    var submitComment = function () {
      if (!area.value.trim()) {
        return;
      }
      var body = { start: selection.start, end: selection.end, quote: selection.quote, body: area.value };
      return act("/api/threads", body, function () {
        delete state.texts["new"];
        state.composing = false;
        state.selection = null;
        window.getSelection().removeAllRanges();
      });
    };
    area = textArea("new", "Comment", submitComment);
    return el(
      "article",
      { class: "thread-card composer" },
      el("div", { class: "meta", text: "New comment on selection" }),
      el("blockquote", { text: preview }),
      area,
      el(
        "div",
        { class: "row" },
        el("button", { type: "button", class: "primary", "data-command": "save-draft", text: "Add draft" }),
        el("button", { type: "button", "data-command": "cancel-comment", text: "Cancel" })
      )
    );
  }

  function renderGeneralComposer() {
    var area;
    var submitMessage = function () {
      if (!area.value.trim()) {
        return;
      }
      return act("/api/general-threads", { body: area.value }, function () { delete state.texts["general"]; });
    };
    area = textArea("general", "Message about the page as a whole", submitMessage);
    return el(
      "article",
      { class: "thread-card composer" },
      el("div", { class: "meta", text: "General message" }),
      area,
      el("div", { class: "row" }, el("button", { type: "button", class: "primary", "data-command": "save-draft", text: "Add draft" }))
    );
  }

  function renderThreads(data) {
    threadsEl.replaceChildren();
    var active = data.session.state === "active";
    if (state.composing && state.selection && active) {
      threadsEl.append(renderComposer());
    }
    if (active) {
      threadsEl.append(renderGeneralComposer());
    }
    var split = Segments.splitThreads(data.threads);
    var open = split.open;
    var gone = split.gone;
    var resolved = split.resolved;
    open.forEach(function (thread) { threadsEl.append(renderThread(thread, active)); });
    if (!open.length && !state.composing) {
      threadsEl.append(el("p", { class: "empty", text: "Select text in the document to start a comment." }));
    }
    if (gone.length) {
      threadsEl.append(el("h2", { class: "threads-heading", text: "No longer on the page" }));
      gone.forEach(function (thread) { threadsEl.append(renderThread(thread, active)); });
    }
    resolvedListEl.replaceChildren();
    resolved.forEach(function (thread) { resolvedListEl.append(renderThread(thread, active)); });
    if (!resolved.length) {
      resolvedListEl.append(el("p", { class: "empty", text: "No resolved threads." }));
    }
    resolvedPanelEl.hidden = !state.showResolved;
    var toggle = $("resolved-toggle");
    toggle.textContent = "☰ " + resolved.length;
    toggle.setAttribute("aria-expanded", String(state.showResolved));
  }

  function renderBar(data) {
    var active = data.session.state === "active";
    $("show-changes").setAttribute("aria-pressed", String(state.showChanges));
    $("removed-option").hidden = !state.showChanges;
    var title = data.file.ok ? Segments.leadingTitle(data.file.content) : null;
    var name = Segments.displayName(data.session.name, title, data.session.file);
    if (!state.renamingSession) {
      $("file-name").textContent = name;
    }
    document.title = Segments.displayName(data.session.name, title, "Idea review");
    var badge = $("session-state");
    badge.textContent = active ? "Active" : "Stopped";
    badge.className = "badge " + (active ? "ok" : "stopped");
    var base = data.base;
    var summary = "Accepted v" + base.version_id + " (" + base.kind + ")";
    if (state.showChanges && data.diff) {
      summary += " → live: +" + data.diff.added_words + " / −" + data.diff.removed_words + " words";
    }
    $("diff-summary").textContent = summary;
    var send = $("send");
    send.textContent = data.draft_count ? "Send (" + data.draft_count + ")" : "Send";
    send.disabled = !active || !data.draft_count;
    $("commit").disabled = !active || !data.file.ok;
    $("stop").disabled = !active;
    updateBanner({ stopped: !active });
  }

  var claudeSessionId = null;

  function buildSessionIdRow() {
    var copyButton = el("button", { type: "button", class: "session-id-copy", "data-command": "copy-session-id", text: "Copy" });
    // Keeps focus in the rename field so clicking Copy does not trigger its save-on-blur.
    copyButton.addEventListener("mousedown", function (event) { event.preventDefault(); });
    return el("div", { class: "session-id-row" },
      el("span", { text: "Claude Code session ID: " }),
      el("code", { text: claudeSessionId }),
      copyButton);
  }

  function startRename() {
    if (state.renamingSession || !state.data) {
      return;
    }
    state.renamingSession = true;
    var restoreFocus = rememberFocus(document.activeElement);
    var nameEl = $("file-name");
    var input = el("input", { type: "text", class: "rename-input", maxlength: "200" });
    input.defaultValue = state.data.session.name || nameEl.textContent;
    var idRow = claudeSessionId ? buildSessionIdRow() : null;
    var finished = false;
    function finish(save) {
      if (finished) {
        return;
      }
      finished = true;
      state.renamingSession = false;
      state.finishRename = null;
      input.remove();
      if (idRow) {
        idRow.remove();
      }
      nameEl.hidden = false;
      if (save) {
        act("/api/name", { name: input.value });
      } else {
        renderBar(state.data);
      }
    }
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        finish(true);
        restoreFocus();
      }
    });
    state.finishRename = function (save) {
      finish(save);
      restoreFocus();
    };
    input.addEventListener("blur", function () { finish(true); });
    nameEl.hidden = true;
    nameEl.after(input);
    if (idRow) {
      input.after(idRow);
    }
    input.focus();
    input.select();
  }

  $("file-name").addEventListener("click", function () { runCommand("rename"); });

  /* ---- leaving the page --------------------------------------------------------- */

  function hasUnsavedRename() {
    var input = document.querySelector(".rename-input");
    return !!input && input.value !== input.defaultValue;
  }

  window.addEventListener("beforeunload", function (event) {
    var threadIds = state.data ? state.data.threads.map(function (thread) { return thread.id; }) : [];
    if (hasUnsavedRename() || Segments.hasUnsavedText(state.texts, threadIds)) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  /* ---- header dropdowns --------------------------------------------------------- */

  /* Puts the panel under its button, right edges aligned as far as the window allows. */
  function placeUnder(panel, toggle) {
    var button = toggle.getBoundingClientRect();
    var left = Math.min(button.right, window.innerWidth - 8) - panel.offsetWidth;
    var top = button.bottom + 4;
    panel.style.left = Math.max(8, left) + "px";
    panel.style.top = top + "px";
    panel.style.setProperty("--dropdown-top", top + "px");
  }

  /* Keeps an open dropdown under its button and calls close on a press elsewhere. */
  function attachDropdown(panel, toggle, close) {
    /* The press is left to take effect, so it still focuses or selects what it lands on. */
    document.addEventListener("mousedown", function (event) {
      if (!panel.hidden && event.target !== toggle && !panel.contains(event.target)) {
        close();
      }
    });

    /* A click inside an embedded frame reaches this page only as the window losing focus to it. */
    window.addEventListener("blur", function () {
      setTimeout(function () {
        if (!panel.hidden && document.activeElement && document.activeElement.tagName === "IFRAME") {
          close();
        }
      }, 0);
    });

    window.addEventListener("resize", function () {
      if (!panel.hidden) {
        placeUnder(panel, toggle);
      }
    });
  }

  /* ---- session picker ----------------------------------------------------------- */

  var pickerToggleEl = $("sessions-toggle");
  var pickerEl = $("sessions-panel");
  var pickerListEl = $("sessions-list");
  var pickerMessageEl = $("sessions-message");
  var pickerFilterEl = $("sessions-filter");
  /* generation changes on every close, so that replies to an earlier opening are ignored. */
  var picker = { open: false, generation: 0, timer: null, shown: "", selected: null, restoreFocus: null };

  function showPickerMessage(message, isError) {
    pickerMessageEl.hidden = !message;
    pickerMessageEl.textContent = message;
    pickerMessageEl.className = isError ? "error" : "";
  }

  function pickerRows() {
    return Array.prototype.slice.call(pickerListEl.querySelectorAll("a"));
  }

  function pickerRow(page, userHome) {
    var key = page.id + "/" + page.file;
    var current = page.id === PAGE_ID && page.file === DOCUMENT_PATH;
    var props = { href: page.address, "data-page": key };
    if (current) {
      props["aria-current"] = "page";
    }
    return el("li", {}, el("a", props,
      el("span", { class: "session-name", text: page.name }),
      el("span", { class: "session-folder", text: Segments.shortenHome(page.folder, userHome) }),
      el("span", { class: "session-flags" },
        el("span", { class: page.live ? "session-live" : "session-ended", text: page.live ? "live" : "ended" }),
        page.needs_input ? el("span", { class: "badge pending", text: "needs your input" }) : null,
        current ? el("span", { class: "badge", text: "this page" }) : null)));
  }

  /* Rebuilt only when the list changes, keeping the focused row and the scroll position. */
  function renderPicker(payload) {
    var signature = JSON.stringify(payload);
    if (signature === picker.shown) {
      return;
    }
    picker.shown = signature;
    var focused = pickerListEl.contains(document.activeElement) ? document.activeElement.dataset.page : null;
    var scroll = pickerEl.scrollTop;
    pickerListEl.replaceChildren.apply(pickerListEl, Segments.orderPages(payload.pages).map(function (page) {
      return pickerRow(page, payload.user_home);
    }));
    pickerEl.scrollTop = scroll;
    filterPicker();
    pickerRows().forEach(function (row) {
      if (row.dataset.page === focused) {
        row.focus({ preventScroll: true });
      }
    });
  }

  function shownPickerRows() {
    return pickerRows().filter(function (row) { return !row.parentNode.hidden; });
  }

  function selectPickerRow(row) {
    picker.selected = row ? row.dataset.page : null;
    pickerRows().forEach(function (other) {
      other.classList.toggle("key-current", other === row);
    });
    if (row) {
      row.scrollIntoView({ block: "nearest" });
    }
  }

  /* Hides the rows the filter rules out and keeps one of the others selected, preferring the row
     already selected and then this page's own. */
  function filterPicker() {
    var rows = pickerRows();
    var matches = Segments.filterByQuery(rows, pickerFilterEl.value, function (row) {
      return row.querySelector(".session-name").textContent + " " + row.querySelector(".session-folder").textContent;
    });
    rows.forEach(function (row) { row.parentNode.hidden = matches.indexOf(row) === -1; });
    var kept = matches.filter(function (row) { return row.dataset.page === picker.selected; })[0];
    var current = matches.filter(function (row) { return row.hasAttribute("aria-current"); })[0];
    selectPickerRow(kept || current || matches[0]);
  }

  function movePickerSelection(step) {
    var rows = shownPickerRows();
    var index = rows.findIndex(function (row) { return row.dataset.page === picker.selected; });
    var row = rows[Segments.stepIndex(index, step, rows.length)];
    var rowFocused = pickerListEl.contains(document.activeElement);
    selectPickerRow(row);
    if (rowFocused && row) {
      row.focus();
    }
  }

  function loadPicker(generation) {
    fetch("/_idea-review/api/pages")
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (generation !== picker.generation) {
          return;
        }
        if (!payload.ok) {
          throw new Error(payload.error.message);
        }
        showPickerMessage(payload.pages.length ? "" : "There are no sessions.", false);
        renderPicker(payload);
      })
      .catch(function (error) {
        if (generation === picker.generation) {
          showPickerMessage("Cannot load the session list: " + error.message, true);
        }
      })
      .then(function () {
        if (generation === picker.generation) {
          picker.timer = setTimeout(function () { loadPicker(generation); }, PICKER_POLL_MILLISECONDS);
        }
      });
  }

  function openPicker() {
    picker.restoreFocus = rememberFocus(document.activeElement);
    picker.open = true;
    picker.selected = null;
    picker.shown = "";
    pickerFilterEl.value = "";
    pickerListEl.replaceChildren();
    showPickerMessage("Loading…", false);
    pickerEl.hidden = false;
    pickerToggleEl.setAttribute("aria-expanded", "true");
    placeUnder(pickerEl, pickerToggleEl);
    pickerFilterEl.focus();
    loadPicker(picker.generation);
  }

  function closePicker() {
    picker.open = false;
    picker.generation += 1;
    clearTimeout(picker.timer);
    pickerEl.hidden = true;
    pickerToggleEl.setAttribute("aria-expanded", "false");
  }

  function dismissPicker() {
    closePicker();
    picker.restoreFocus();
  }

  pickerFilterEl.addEventListener("input", function () {
    picker.selected = null;
    filterPicker();
  });

  pickerEl.addEventListener("keydown", function (event) {
    var stroke = Segments.keyStroke(event);
    var step = stroke === "ArrowDown" || stroke === "C-n" ? 1 : stroke === "ArrowUp" || stroke === "C-p" ? -1 : 0;
    if (step) {
      event.preventDefault();
      movePickerSelection(step);
    } else if (stroke === "Enter" && event.target === pickerFilterEl) {
      event.preventDefault();
      shownPickerRows().forEach(function (row) {
        if (row.dataset.page === picker.selected) {
          row.click();
        }
      });
    }
  });

  attachDropdown(pickerEl, pickerToggleEl, closePicker);
  window.addEventListener("pagehide", closePicker);

  /* ---- keyboard thread viewer ------------------------------------------------- */

  var viewerEl = $("thread-viewer");
  var viewerDialogEl = $("thread-viewer-dialog");
  var viewerBodyEl = $("thread-viewer-body");

  /* Every unresolved thread: those quoting text on the page in page order, then those whose quoted text is gone. */
  function unresolvedThreads(threads) {
    var split = Segments.splitThreads(threads);
    return split.open.concat(split.gone);
  }

  /* Distance from the top of the visible document to the thread's quoted text; null when it is not in the document. */
  function quoteOffsetFromViewTop(thread) {
    var span = docEl.querySelector('[data-threads~="' + thread.id + '"]');
    if (!span) {
      return null;
    }
    return span.getBoundingClientRect().top - docEl.getBoundingClientRect().top;
  }

  function firstThreadAtOrBelowScroll(threads) {
    var below = threads.filter(function (thread) {
      var offset = quoteOffsetFromViewTop(thread);
      return offset !== null && offset >= 0;
    });
    return below.length ? below[0] : threads[0];
  }

  /* The thread the viewer shows. When it has left the unresolved list (resolved, say) the viewer moves to the thread now at its position. */
  function viewerThread(threads) {
    if (!threads.length) {
      return null;
    }
    var found = threads.findIndex(function (thread) { return thread.id === state.viewer.threadId; });
    var index = found >= 0 ? found : Math.min(state.viewer.index, threads.length - 1);
    state.viewer.index = index;
    state.viewer.threadId = threads[index].id;
    return threads[index];
  }

  function renderViewer(data) {
    viewerEl.hidden = !state.viewer.open;
    if (!state.viewer.open) {
      viewerBodyEl.replaceChildren();
      return;
    }
    var threads = unresolvedThreads(data.threads);
    var thread = viewerThread(threads);
    var bodyScroll = viewerBodyEl.scrollTop;
    $("thread-viewer-title").textContent = thread && thread.general ? "General comment" : "Thread";
    $("thread-viewer-count").textContent = thread ? state.viewer.index + 1 + " of " + threads.length : "";
    viewerBodyEl.replaceChildren(
      thread ? renderThread(thread, data.session.state === "active") : el("p", { class: "empty", text: "No open threads" })
    );
    viewerBodyEl.scrollTop = bodyScroll;
  }

  function focusViewerReply() {
    var area = viewerBodyEl.querySelector("textarea");
    if (area) {
      area.focus({ preventScroll: true });
    } else {
      viewerDialogEl.focus({ preventScroll: true });
    }
  }

  function showViewerThread(thread) {
    if (!state.viewer.open) {
      state.viewer.restoreFocus = rememberFocus(document.activeElement);
    }
    state.viewer.open = true;
    state.viewer.threadId = thread ? thread.id : null;
    if (thread) {
      showInDocument(thread);
    } else {
      renderAll();
    }
    focusViewerReply();
  }

  function closeViewer() {
    state.viewer.open = false;
    renderAll();
    state.viewer.restoreFocus();
  }

  function stepViewer() {
    var threads = unresolvedThreads(state.data.threads);
    if (!state.viewer.open) {
      showViewerThread(threads.length ? firstThreadAtOrBelowScroll(threads) : null);
      return;
    }
    var current = viewerThread(threads);
    showViewerThread(current ? threads[(state.viewer.index + 1) % threads.length] : null);
  }

  viewerEl.addEventListener("click", function (event) {
    if (event.target === viewerEl) {
      closeViewer();
    }
  });
  function renderAll() {
    var data = state.data;
    var focus = document.activeElement;
    var focusKey = focus && focus.dataset ? focus.dataset.key : null;
    var focusInViewer = !!focus && viewerEl.contains(focus);
    var caret = focusKey ? [focus.selectionStart, focus.selectionEnd] : null;
    var documentScroll = docEl.scrollTop;
    var threadScroll = threadsEl.scrollTop;
    var resolvedScroll = resolvedListEl.scrollTop;
    var selection = state.selection;
    var restoreControl = rememberFocus(focus);

    renderBar(data);
    renderDocument(data);
    renderThreads(data);
    renderViewer(data);

    docEl.scrollTop = documentScroll;
    renderToc(data);
    renderTasks(data);
    threadsEl.scrollTop = threadScroll;
    resolvedListEl.scrollTop = resolvedScroll;
    if (focusKey) {
      var scope = focusInViewer && state.viewer.open ? viewerEl : document;
      var restored = scope.querySelector('[data-key="' + focusKey.replace(/"/g, "") + '"]');
      if (restored) {
        restored.focus({ preventScroll: true });
        restored.setSelectionRange(caret[0], caret[1]);
      }
    } else if (focusInViewer && state.viewer.open) {
      viewerDialogEl.focus({ preventScroll: true });
    } else if (selection && !state.composing) {
      restoreSelection(selection);
    }
    restoreControl();
    applyMarks();
  }

  function restoreSelection(selection) {
    var from = offsetToPoint(selection.start);
    var to = offsetToPoint(selection.end);
    var current = window.getSelection();
    if (!from || !to || current.isCollapsed === false) {
      return;
    }
    var range = document.createRange();
    range.setStart(from.node, from.offset);
    range.setEnd(to.node, to.offset);
    current.removeAllRanges();
    current.addRange(range);
  }

  function apply(data) {
    state.waiting = null;
    state.data = data;
    renderAll();
  }

  function showInDocument(thread) {
    state.focusedThread = thread.id;
    renderAll();
    var target = docEl.querySelector('[data-threads~="' + thread.id + '"]');
    if (target) {
      target.scrollIntoView({ block: "center" });
    }
  }

  /* ---- events ------------------------------------------------------------------- */

  document.addEventListener("selectionchange", onSelectionChange);
  document.addEventListener("mousedown", function () { state.pointerDown = true; });
  document.addEventListener("mouseup", function () {
    state.pointerDown = false;
    if (state.waiting) {
      apply(state.waiting);
    }
  });

  commentButton.addEventListener("mousedown", function (event) { event.preventDefault(); });

  /* Opens the composer on the recorded selection and puts the cursor in it. */
  function startComment() {
    state.selectionAnchor = null;
    state.composing = true;
    state.viewer.open = false;
    state.showResolved = false;
    setThreadsOpen(true);
    commentButton.hidden = true;
    renderAll();
    var area = threadsEl.querySelector('[data-key="new"]');
    if (area) {
      area.focus();
    }
  }

  function isTextEntryTarget(target) {
    return !!target && !!target.closest && !!target.closest("input:not([type=checkbox]), textarea, [contenteditable]:not([contenteditable=false])");
  }

  docEl.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a[href]");
    if (link && !window.getSelection().isCollapsed) {
      event.preventDefault();
      return;
    }
    var span = event.target.closest && event.target.closest("[data-threads]");
    if (!span || !window.getSelection().isCollapsed) {
      return;
    }
    state.focusedThread = Number(span.dataset.threads.split(" ")[0]);
    setThreadsOpen(true);
    renderAll();
    var card = document.querySelector('[data-thread="' + state.focusedThread + '"]');
    if (card) {
      card.scrollIntoView({ block: "nearest" });
    }
  });

  function sendAllDrafts() {
    if (!$("send").disabled) {
      act("/api/send");
    }
  }

  $("show-removed").addEventListener("change", function (event) {
    state.showRemoved = event.target.checked;
    renderAll();
  });

  poll();

  /* ---- Claude Code session panel ---------------------------------------------- */

  var sessionPanelEl = $("session-panel");
  var sessionBodyEl = $("session-body");
  var sessionOpen = true;

  function formatClock(iso) {
    var date = new Date(iso);
    return isNaN(date.getTime()) ? "" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  /* Each message is parsed on its own, so a truncated message with an open code fence cannot swallow
     the messages after it; text that fails to parse is shown as plain text. */
  function markdownBody(className, text) {
    var body = el("div", { class: className });
    var fragment = document.createDocumentFragment();
    try {
      appendBlocks(fragment, Markdown.parse(text), { content: text, marks: [] });
    } catch (error) {
      body.textContent = text;
      return body;
    }
    body.append(fragment);
    return body;
  }

  function formatTokens(count) {
    if (count >= 1e6) {
      return (count / 1e6).toFixed(1) + "M";
    }
    return count >= 1e3 ? Math.round(count / 1e3) + "k" : String(count);
  }

  function renderSessionCost(cost, contextTokens) {
    var costEl = $("session-cost");
    if (!cost || !cost.tokens) {
      costEl.textContent = "";
      costEl.title = "";
      return;
    }
    costEl.textContent = "$" + cost.usd.toFixed(2) + (cost.partial ? "+" : "") + (contextTokens ? " · Context: " + formatTokens(contextTokens) + " tokens" : "") + (cost.partial ? " · partial" : "");
    var processed = "Total: " + formatTokens(cost.tokens) + " tokens processed across all calls, incl. helpers";
    costEl.title = processed + "\n" + Object.keys(cost.models).map(function (model) {
      var item = cost.models[model];
      return model + ": " + (item.usd === null ? "no price" : "$" + item.usd.toFixed(2)) + ", " + formatTokens(item.tokens) + " tokens (input " + formatTokens(item.input) + ", output " + formatTokens(item.output) + ", cache write " + formatTokens(item.cache_write_5m + item.cache_write_1h) + ", cache read " + formatTokens(item.cache_read) + ")";
    }).join("\n");
  }

  function renderSession(payload) {
    $("session-note").textContent = payload.error || "";
    renderSessionCost(payload.cost, payload.contextTokens);
    var conversationEl = $("session-conversation");
    var activityEl = $("session-activity");
    var stickToEnd = conversationEl.parentNode.scrollHeight - conversationEl.parentNode.scrollTop - conversationEl.parentNode.clientHeight < 40;
    conversationEl.replaceChildren.apply(conversationEl, payload.conversation.map(function (message) {
      return el("div", { class: "session-message " + message.role },
        el("div", { class: "meta" }, el("strong", { text: message.role === "user" ? "You" : "Claude" }), el("time", { text: formatClock(message.time) })),
        markdownBody("body markdown", message.text));
    }));
    activityEl.replaceChildren.apply(activityEl, payload.activity.map(function (step) {
      var text = step.kind === "reasoning" ? markdownBody("text markdown", step.text) : el("span", { class: "text", text: step.text });
      return el("div", { class: "session-step " + step.kind }, el("time", { text: formatClock(step.time) }), text);
    }));
    if (stickToEnd) {
      conversationEl.parentNode.scrollTop = conversationEl.parentNode.scrollHeight;
    }
  }

  var agentsToggleEl = $("agents-toggle");
  var agentsModalEl = $("agents-modal");
  var agentsListEl = $("agents-list");

  function formatStarted(iso) {
    var date = new Date(iso);
    return isNaN(date.getTime()) ? "" : "started " + formatClock(iso);
  }

  function renderSubagents(subagents) {
    agentsToggleEl.hidden = false;
    agentsToggleEl.textContent = "Agents (" + subagents.length + ")";
    if (!subagents.length) {
      agentsListEl.replaceChildren(el("div", { class: "agents-empty", text: "No sub-agents yet" }));
      return;
    }
    agentsListEl.replaceChildren.apply(agentsListEl, subagents.map(function (agent) {
      return el("div", { class: "agent-row" },
        el("div", { class: "agent-line" },
          el("strong", { class: "agent-description", text: agent.description }),
          el("span", { class: "badge agent-state " + agent.state, text: agent.state })),
        el("div", { class: "agent-meta", text: [agent.type, agent.model, formatStarted(agent.started)].filter(Boolean).join(" · ") }),
        agent.latestStep ? el("div", { class: "agent-step", text: agent.latestStep }) : null);
    }));
  }

  var restoreAgentsFocus = null;

  function setAgentsModalOpen(open) {
    if (open) {
      restoreAgentsFocus = rememberFocus(document.activeElement);
    }
    agentsModalEl.hidden = !open;
    agentsToggleEl.setAttribute("aria-expanded", String(open));
    if (open) {
      $("agents-close").focus();
    } else {
      restoreAgentsFocus();
    }
  }

  agentsModalEl.addEventListener("click", function (event) {
    if (event.target === agentsModalEl) {
      setAgentsModalOpen(false);
    }
  });
  function renderClaudeStatus(claudeState) {
    var label = Segments.claudeStatusLabel(claudeState, Date.now() / 1000);
    var statusEl = $("claude-status");
    statusEl.hidden = !label;
    statusEl.className = "claude-status" + (label ? " " + label.kind : "");
    $("claude-status-text").textContent = label ? label.text : "";
  }

  /* ---- recycling the Claude Code session ----------------------------------------- */

  var recycleButtonEl = $("recycle");
  var recycleStatusEl = $("recycle-status");
  var recycleKey = null;
  var recycleHandedOverToClaudec = false;
  var recycleSession = { enabled: false };

  function recycleCommand(payload) {
    return payload.recycle === "ready" && !payload.claudec ? "claudes-from " + payload.sessionId : null;
  }

  function cancelRecycleButton() {
    return el("button", { type: "button", "data-command": "cancel-recycle", text: "Cancel" });
  }

  /* Rebuilt only when what it shows changes, so a Copy button keeps its "Copied" label between polls. */
  function renderRecycle(payload) {
    var key = [payload.enabled, payload.recycle, payload.claudec, payload.sessionId].join("|");
    if (key === recycleKey) {
      return;
    }
    recycleKey = key;
    recycleSession = payload;
    recycleHandedOverToClaudec = payload.recycle === "ready" && payload.claudec;
    recycleButtonEl.hidden = !payload.enabled || Boolean(payload.recycle);
    recycleStatusEl.hidden = !payload.enabled || !payload.recycle;
    if (!payload.recycle) {
      return;
    }
    if (payload.recycle === "requested") {
      recycleStatusEl.replaceChildren("Handing over…", cancelRecycleButton());
    } else if (payload.claudec) {
      recycleStatusEl.replaceChildren("Handed over. A new session is starting and this page reconnects by itself.");
    } else {
      recycleStatusEl.replaceChildren(
        "Handed over. Quit Claude, then paste this into a terminal in the same folder:",
        el("code", { text: recycleCommand(payload) }),
        el("button", { type: "button", "data-command": "copy-recycle", text: "Copy" }),
        cancelRecycleButton());
    }
  }

  function renderRecycleServerGone() {
    if (recycleHandedOverToClaudec) {
      recycleKey = null;
      recycleStatusEl.replaceChildren("Waiting for the new session…");
    }
  }

  function pollSession() {
    fetch(APP_ROUTE_PREFIX + "/api/session?" + DOCUMENT_QUERY)
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          return;
        }
        updateBanner({ ended: !payload.live });
        renderClaudeStatus(payload.claudeState);
        renderRecycle(payload);
        claudeSessionId = payload.sessionId || null;
        if (payload.enabled) {
          sessionPanelEl.hidden = false;
          var restoreControl = rememberFocus(document.activeElement);
          renderSession(payload);
          restoreControl();
          renderSubagents(payload.subagents || []);
          applyMarks();
        }
      })
      .catch(renderRecycleServerGone)
      .then(function () { setTimeout(pollSession, SESSION_POLL_MILLISECONDS); });
  }

  var SESSION_HEIGHT_KEY = "idea-review.sessionHeight";
  var SESSION_HEIGHT_MAX_FRACTION = 0.85;
  var SESSION_HEIGHT_STEP = 24;
  var sessionResizerEl = $("session-resizer");
  var sessionHeadEl = $("session-head");
  var sessionHeight = null;
  var sessionResizeFrame = 0;

  function minSessionHeight() {
    return sessionPanelEl.querySelector(".panel-head").offsetHeight + sessionResizerEl.offsetHeight;
  }

  function maxSessionHeight() {
    return Math.round(window.innerHeight * SESSION_HEIGHT_MAX_FRACTION);
  }

  function setSessionHeight(height) {
    sessionHeight = Segments.clampSize(height, minSessionHeight(), maxSessionHeight());
    sessionPanelEl.style.setProperty("--session-height", sessionHeight + "px");
    sessionResizerEl.setAttribute("aria-valuemin", String(minSessionHeight()));
    sessionResizerEl.setAttribute("aria-valuemax", String(maxSessionHeight()));
    sessionResizerEl.setAttribute("aria-valuenow", String(sessionHeight));
  }

  function loadSessionHeight() {
    try {
      var saved = Number(window.localStorage.getItem(SESSION_HEIGHT_KEY));
      return saved > 0 && isFinite(saved) ? saved : null;
    } catch (error) {
      return null;
    }
  }

  function saveSessionHeight() {
    try {
      window.localStorage.setItem(SESSION_HEIGHT_KEY, String(sessionHeight));
    } catch (error) {
      /* storage unavailable: the height lasts for this page only */
    }
  }

  sessionResizerEl.addEventListener("pointerdown", function (event) {
    if (event.button !== 0) {
      return;
    }
    event.preventDefault();
    var startY = event.clientY;
    var startHeight = sessionPanelEl.offsetHeight;
    var pendingHeight = startHeight;
    sessionResizerEl.setPointerCapture(event.pointerId);
    sessionResizerEl.classList.add("dragging");
    document.body.classList.add("resizing-session");

    function onMove(moveEvent) {
      pendingHeight = startHeight + (startY - moveEvent.clientY);
      if (!sessionResizeFrame) {
        sessionResizeFrame = requestAnimationFrame(function () {
          sessionResizeFrame = 0;
          setSessionHeight(pendingHeight);
        });
      }
    }

    function onEnd() {
      sessionResizerEl.removeEventListener("pointermove", onMove);
      sessionResizerEl.removeEventListener("pointerup", onEnd);
      sessionResizerEl.removeEventListener("pointercancel", onEnd);
      cancelAnimationFrame(sessionResizeFrame);
      sessionResizeFrame = 0;
      setSessionHeight(pendingHeight);
      saveSessionHeight();
      sessionResizerEl.classList.remove("dragging");
      document.body.classList.remove("resizing-session");
    }

    sessionResizerEl.addEventListener("pointermove", onMove);
    sessionResizerEl.addEventListener("pointerup", onEnd);
    sessionResizerEl.addEventListener("pointercancel", onEnd);
  });

  sessionResizerEl.addEventListener("keydown", function (event) {
    var direction = event.key === "ArrowUp" ? 1 : event.key === "ArrowDown" ? -1 : 0;
    if (!direction) {
      return;
    }
    event.preventDefault();
    setSessionHeight(sessionPanelEl.offsetHeight + direction * SESSION_HEIGHT_STEP);
    saveSessionHeight();
  });

  window.addEventListener("resize", function () {
    if (sessionHeight !== null) {
      setSessionHeight(sessionHeight);
    }
  });

  function toggleSession() {
    sessionOpen = !sessionOpen;
    sessionBodyEl.hidden = !sessionOpen;
    sessionPanelEl.classList.toggle("collapsed", !sessionOpen);
    sessionHeadEl.setAttribute("aria-expanded", String(sessionOpen));
  }

  function isNestedControl(target) {
    var control = target.closest("button, a, input, select, textarea");
    return control !== null && control !== sessionHeadEl && sessionHeadEl.contains(control);
  }

  sessionHeadEl.addEventListener("click", function (event) {
    if (!isNestedControl(event.target)) {
      runCommand("session-panel");
    }
  });

  sessionHeadEl.addEventListener("keydown", function (event) {
    if ((event.key === "Enter" || event.key === " ") && event.target === sessionHeadEl) {
      event.preventDefault();
      runCommand("session-panel");
    }
  });

  var savedSessionHeight = loadSessionHeight();
  if (savedSessionHeight !== null) {
    setSessionHeight(savedSessionHeight);
  }

  pollSession();

  /* ---- table of contents ------------------------------------------------------- */

  var TOC_OPEN_KEY = "idea-review.tocOpen";
  var TOC_ACTIVE_OFFSET = 8;
  var sidebarEl = $("sidebar");
  var tocEl = $("toc");
  var tocToggleEl = $("toc-toggle");
  var tocHeadings = [];
  var tocLinks = [];
  var tocActive = -1;
  var tocPinned = false;
  var tocFrame = 0;
  var tocOpen = loadTocOpen();

  function loadTocOpen() {
    try {
      return window.localStorage.getItem(TOC_OPEN_KEY) !== "false";
    } catch (error) {
      return true;
    }
  }

  function setTocOpen(open) {
    tocOpen = open;
    docEl.parentNode.classList.toggle("toc-closed", !open);
    tocToggleEl.setAttribute("aria-pressed", String(open));
    try {
      window.localStorage.setItem(TOC_OPEN_KEY, String(open));
    } catch (error) {
      /* storage unavailable: the state lasts for this page only */
    }
  }

  function documentHeadings(data) {
    if (!data.file.ok) {
      return [];
    }
    try {
      return Markdown.headings(data.file.content);
    } catch (error) {
      return [];
    }
  }

  /* The element in the document that marks the top of a heading's section. */
  function headingTarget(index) {
    if (state.showChanges) {
      return docEl.querySelector('[data-line="' + tocHeadings[index].line + '"]');
    }
    return docEl.querySelectorAll("h1, h2, h3, h4, h5, h6")[index] || null;
  }

  function setTocActive(index) {
    if (index === tocActive) {
      return;
    }
    if (tocLinks[tocActive]) {
      tocLinks[tocActive].classList.remove("active");
      tocLinks[tocActive].removeAttribute("aria-current");
    }
    tocActive = index;
    var link = tocLinks[index];
    if (!link) {
      return;
    }
    link.classList.add("active");
    link.setAttribute("aria-current", "location");
    var linkTop = link.offsetTop;
    if (linkTop < sidebarEl.scrollTop || linkTop + link.offsetHeight > sidebarEl.scrollTop + sidebarEl.clientHeight) {
      sidebarEl.scrollTop = linkTop - sidebarEl.clientHeight / 2;
    }
  }

  /* The current section is the last heading at or above the top of the document pane. */
  function updateTocActive() {
    tocFrame = 0;
    if (tocPinned || !tocHeadings.length) {
      return;
    }
    var limit = docEl.getBoundingClientRect().top + TOC_ACTIVE_OFFSET;
    var current = 0;
    for (var index = 0; index < tocHeadings.length; index++) {
      var target = headingTarget(index);
      if (target && target.getBoundingClientRect().top <= limit) {
        current = index;
      }
    }
    setTocActive(current);
  }

  function scheduleTocActive() {
    if (!tocFrame) {
      tocFrame = requestAnimationFrame(updateTocActive);
    }
  }

  function goToHeading(index) {
    var target = headingTarget(index);
    if (!target) {
      return;
    }
    tocPinned = true;
    docEl.scrollTop += target.getBoundingClientRect().top - docEl.getBoundingClientRect().top;
    setTocActive(index);
  }

  function renderToc(data) {
    var scroll = sidebarEl.scrollTop;
    tocHeadings = documentHeadings(data);
    tocLinks = [];
    tocActive = -1;
    if (!tocHeadings.length) {
      tocEl.replaceChildren(el("p", { id: "toc-empty", text: "No headings" }));
      return;
    }
    var list = el("ol", { id: "toc-list" });
    tocHeadings.forEach(function (heading, index) {
      var link = el("a", { href: "#", text: heading.text || "(untitled)", title: heading.text });
      link.addEventListener("click", function (event) {
        event.preventDefault();
        goToHeading(index);
      });
      tocLinks.push(link);
      list.append(el("li", { class: "level-" + heading.level }, link));
    });
    tocEl.replaceChildren(list);
    sidebarEl.scrollTop = scroll;
    tocPinned = false;
    updateTocActive();
  }

  /* ---- tasks ------------------------------------------------------------------- */

  var tasksEl = $("tasks");

  function taskElement(task) {
    var box = el("input", { type: "checkbox", disabled: "", "aria-label": task.state === "done" ? "Done" : "Not done" });
    box.checked = task.state === "done";
    var item = el("li", { class: task.state, "data-task": String(task.id) }, box, markdownBody("task-text markdown", task.text));
    if (task.state === "needs_input") {
      item.append(el("span", { class: "needs-you", text: "needs you", title: "Claude is waiting for your input" }));
    }
    item.append(
      el("button", {
        class: "task-clear",
        type: "button",
        title: "Clear this task",
        "aria-label": "Clear task",
        "data-command": "clear-task",
      }, "×")
    );
    return item;
  }

  function renderTasks(data) {
    var tasks = data.tasks || [];
    var clearDone = el("button", { type: "button", "data-command": "clear-done", text: "Clear done" });
    clearDone.disabled = !tasks.some(function (task) { return task.state === "done"; });
    var head = el("div", { class: "tasks-head" }, el("strong", { text: "Tasks" }), clearDone);
    if (!tasks.length) {
      tasksEl.replaceChildren(head, el("p", { id: "tasks-empty", text: "No tasks yet" }));
      return;
    }
    var list = el("ul", { id: "tasks-list" });
    tasks.forEach(function (task) { list.append(taskElement(task)); });
    tasksEl.replaceChildren(head, list);
  }

  ["wheel", "touchmove", "keydown", "pointerdown"].forEach(function (name) {
    docEl.addEventListener(name, function () { tocPinned = false; }, { passive: true });
  });
  docEl.addEventListener("scroll", scheduleTocActive, { passive: true });

  setTocOpen(tocOpen);

  /* ---- resizable threads column ------------------------------------------------ */

  var THREADS_WIDTH_KEY = "idea-review.threadsWidth";
  var THREADS_WIDTH_DEFAULT = 380;
  var THREADS_WIDTH_MIN = 240;
  var DOC_WIDTH_MIN = 360;
  var THREADS_WIDTH_STEP = 16;
  var resizerEl = $("threads-resizer");
  var mainEl = docEl.parentNode;
  var threadsWidth = THREADS_WIDTH_DEFAULT;
  var resizeFrame = 0;

  function maxThreadsWidth() {
    return Math.max(THREADS_WIDTH_MIN, mainEl.clientWidth - resizerEl.offsetWidth - DOC_WIDTH_MIN);
  }

  function clampThreadsWidth(width) {
    return Math.round(Math.min(maxThreadsWidth(), Math.max(THREADS_WIDTH_MIN, width)));
  }

  function setThreadsWidth(width) {
    threadsWidth = clampThreadsWidth(width);
    mainEl.style.setProperty("--threads-width", threadsWidth + "px");
    resizerEl.setAttribute("aria-valuemin", String(THREADS_WIDTH_MIN));
    resizerEl.setAttribute("aria-valuemax", String(maxThreadsWidth()));
    resizerEl.setAttribute("aria-valuenow", String(threadsWidth));
  }

  function loadThreadsWidth() {
    try {
      var saved = Number(window.localStorage.getItem(THREADS_WIDTH_KEY));
      return saved > 0 && isFinite(saved) ? saved : THREADS_WIDTH_DEFAULT;
    } catch (error) {
      return THREADS_WIDTH_DEFAULT;
    }
  }

  function saveThreadsWidth() {
    try {
      window.localStorage.setItem(THREADS_WIDTH_KEY, String(threadsWidth));
    } catch (error) {
      /* storage unavailable: the width lasts for this page only */
    }
  }

  function resetThreadsWidth() {
    setThreadsWidth(THREADS_WIDTH_DEFAULT);
    try {
      window.localStorage.removeItem(THREADS_WIDTH_KEY);
    } catch (error) {
      /* storage unavailable */
    }
  }

  resizerEl.addEventListener("pointerdown", function (event) {
    if (event.button !== 0) {
      return;
    }
    event.preventDefault();
    var startX = event.clientX;
    var startWidth = threadsWidth;
    var pendingWidth = threadsWidth;
    resizerEl.setPointerCapture(event.pointerId);
    resizerEl.classList.add("dragging");
    document.body.classList.add("resizing-threads");

    function onMove(moveEvent) {
      pendingWidth = startWidth + (startX - moveEvent.clientX);
      if (!resizeFrame) {
        resizeFrame = requestAnimationFrame(function () {
          resizeFrame = 0;
          setThreadsWidth(pendingWidth);
        });
      }
    }

    function onEnd() {
      resizerEl.removeEventListener("pointermove", onMove);
      resizerEl.removeEventListener("pointerup", onEnd);
      resizerEl.removeEventListener("pointercancel", onEnd);
      cancelAnimationFrame(resizeFrame);
      resizeFrame = 0;
      setThreadsWidth(pendingWidth);
      saveThreadsWidth();
      resizerEl.classList.remove("dragging");
      document.body.classList.remove("resizing-threads");
    }

    resizerEl.addEventListener("pointermove", onMove);
    resizerEl.addEventListener("pointerup", onEnd);
    resizerEl.addEventListener("pointercancel", onEnd);
  });

  resizerEl.addEventListener("dblclick", resetThreadsWidth);

  resizerEl.addEventListener("keydown", function (event) {
    var direction = event.key === "ArrowLeft" ? 1 : event.key === "ArrowRight" ? -1 : 0;
    if (!direction) {
      return;
    }
    event.preventDefault();
    setThreadsWidth(threadsWidth + direction * THREADS_WIDTH_STEP);
    saveThreadsWidth();
  });

  window.addEventListener("resize", function () {
    setThreadsWidth(threadsWidth);
  });

  setThreadsWidth(loadThreadsWidth());

  /* ---- areas, the marker and the selection ------------------------------------- */

  var THREADS_OPEN_KEY = "idea-review.threadsOpen";
  var sessionMessagesEl = $("session-messages");

  /* The column of thread cards in front: the resolved list while it covers the threads. */
  function threadListEl() {
    return state.showResolved ? resolvedListEl : threadsEl;
  }

  /* The scrolling element of an area: "page", "threads" or "session". */
  function areaElement(area) {
    if (area === "page") {
      return docEl;
    }
    return area === "threads" ? threadListEl() : sessionMessagesEl;
  }

  function availableAreas() {
    var areas = ["page"];
    if (state.threadsOpen || state.showResolved) {
      areas.push("threads");
    }
    if (!sessionPanelEl.hidden && sessionOpen) {
      areas.push("session");
    }
    return areas;
  }

  /* The paragraphs, headings, list items, table rows, code blocks and embedded pages the marker can
     stand on, or the non-blank source lines while changes are shown. */
  function pageItems() {
    var selector = state.showChanges ? ".line" : "h1, h2, h3, h4, h5, h6, p, li, tr, pre, .code-block, .math-block, iframe.embedded-page";
    return Array.prototype.filter.call(docEl.querySelectorAll(selector), function (item) {
      var outer = item.parentElement.closest("li, tr, .code-block");
      var partOfAnother = !!outer && item.tagName !== "LI";
      return !partOfAnother && item.getClientRects().length > 0 && item.textContent + (item.getAttribute("src") || "") !== "";
    });
  }

  function areaItems(area) {
    if (area === "page") {
      return pageItems();
    }
    var selector = area === "threads" ? ".thread-card" : ".session-message";
    return Array.prototype.slice.call(areaElement(area).querySelectorAll(selector));
  }

  /* What identifies an item after its area has been drawn again. */
  function itemSignature(item) {
    if (item.dataset.thread) {
      return item.dataset.thread;
    }
    if (item.classList.contains("composer")) {
      return item.querySelector("textarea").dataset.key;
    }
    if (item.classList.contains("code-block")) {
      return item.querySelector(".code-plain").textContent;
    }
    return item.tagName + "|" + (item.getAttribute("src") || item.textContent);
  }

  function rememberItem(items, index) {
    return { index: index, signature: itemSignature(items[index]) };
  }

  function rememberedIndex(items, remembered) {
    return remembered ? Segments.findRemembered(items.map(itemSignature), remembered) : -1;
  }

  function markedItem(area) {
    var items = areaItems(area);
    return items[rememberedIndex(items, state.marker[area])] || null;
  }

  /* The page items from the selection's start to the marker, in page order; none outside a selection. */
  function selectedItems() {
    var items = pageItems();
    var from = rememberedIndex(items, state.selectionAnchor);
    var to = rememberedIndex(items, state.marker.page);
    return from < 0 || to < 0 ? [] : items.slice(Math.min(from, to), Math.max(from, to) + 1);
  }

  /* Draws the marker of each area, the selection and the sign of the current area. */
  function applyMarks() {
    [mainEl, resolvedListEl, sessionPanelEl].forEach(function (root) {
      root.querySelectorAll(".key-current, .key-selected, .key-area").forEach(function (node) {
        node.classList.remove("key-current", "key-selected", "key-area");
      });
    });
    ["page", "threads", "session"].forEach(function (area) {
      var items = areaItems(area);
      var index = rememberedIndex(items, state.marker[area]);
      if (index >= 0) {
        state.marker[area] = rememberItem(items, index);
        items[index].classList.add("key-current");
      }
    });
    selectedItems().forEach(function (item) { item.classList.add("key-selected"); });
    if (state.keyboardUsed) {
      areaElement(state.area).classList.add("key-area");
    }
  }

  function focusArea() {
    var card = state.area === "threads" ? markedItem("threads") : null;
    (card || areaElement(state.area)).focus({ preventScroll: true });
  }

  /* Makes the area current and puts its marker on the item at the index. */
  function markAt(area, items, index, block) {
    if (!items[index]) {
      return;
    }
    state.area = area;
    state.keyboardUsed = true;
    state.marker[area] = rememberItem(items, index);
    applyMarks();
    focusArea();
    tocPinned = false;
    items[index].scrollIntoView({ block: block || "nearest" });
  }

  function firstVisibleIndex(items, scroller) {
    var top = scroller.getBoundingClientRect().top;
    var index = items.findIndex(function (item) { return item.getBoundingClientRect().bottom > top + 1; });
    return index < 0 ? items.length - 1 : index;
  }

  function currentArea() {
    return availableAreas().indexOf(state.area) === -1 ? "page" : state.area;
  }

  function moveMarker(step) {
    var area = currentArea();
    var items = areaItems(area);
    var current = rememberedIndex(items, state.marker[area]);
    var index = current < 0 ? firstVisibleIndex(items, areaElement(area)) : Segments.stepIndex(current, step, items.length);
    markAt(area, items, index);
  }

  function isSectionItem(item) {
    return /^H[1-6]$/.test(item.tagName) || (item.classList.contains("line") && /\bh[1-6]\b/.test(item.className));
  }

  function moveSection(step) {
    var items = pageItems();
    var current = rememberedIndex(items, state.marker.page);
    if (current < 0) {
      current = firstVisibleIndex(items, docEl) - (step > 0 ? 1 : 0);
    }
    var beyond = items.map(function (item, index) { return index; }).filter(function (index) {
      return isSectionItem(items[index]) && (step > 0 ? index > current : index < current);
    });
    markAt("page", items, step > 0 ? beyond[0] : beyond[beyond.length - 1], "start");
  }

  function scrollByLine(step) {
    var scroller = areaElement(currentArea());
    tocPinned = false;
    scroller.scrollBy(0, step * (parseFloat(getComputedStyle(scroller).lineHeight) || 20));
  }

  function goToEdge(toEnd) {
    var area = currentArea();
    var items = areaItems(area);
    markAt(area, items, toEnd ? items.length - 1 : 0);
    var scroller = areaElement(area);
    scroller.scrollTop = toEnd ? scroller.scrollHeight : 0;
  }

  function goToNextArea() {
    var areas = availableAreas();
    state.area = areas[(areas.indexOf(currentArea()) + 1) % areas.length];
    state.keyboardUsed = true;
    applyMarks();
    focusArea();
  }

  function startSelection() {
    var items = pageItems();
    var current = rememberedIndex(items, state.marker.page);
    var index = current < 0 ? firstVisibleIndex(items, docEl) : current;
    if (items[index]) {
      state.selectionAnchor = rememberItem(items, index);
      markAt("page", items, index);
    }
  }

  function endSelection() {
    state.selectionAnchor = null;
    applyMarks();
  }

  /* The source range of an embedded page, which has no text spans to read it from. */
  function iframeRange(frame) {
    var content = fileContent();
    var index = Array.prototype.indexOf.call(docEl.querySelectorAll("iframe.embedded-page"), frame);
    var frames = Markdown.blocksOnLines(content, 1, Segments.splitLines(content).length).filter(function (block) {
      return block.type === "html" && (Markdown.parse(content.slice(block.start, block.end))[0] || {}).type === "iframe";
    });
    return frames[index] || null;
  }

  /* The source range of the text an item shows, or null when it shows none of the file. */
  function itemRange(item) {
    if (item.tagName === "IFRAME") {
      return iframeRange(item);
    }
    var spans = Array.prototype.slice.call(item.querySelectorAll("[data-start]"));
    if (item.dataset.start !== undefined) {
      spans.push(item);
    }
    if (item.tagName === "LI") {
      spans = spans.filter(function (span) { return span.closest("li") === item; });
    }
    return coveringRange(spans.map(function (span) { return { start: spanStart(span), end: spanEnd(span) }; }));
  }

  function coveringRange(ranges) {
    var found = ranges.filter(Boolean);
    if (!found.length) {
      return null;
    }
    return {
      start: Math.min.apply(null, found.map(function (range) { return range.start; })),
      end: Math.max.apply(null, found.map(function (range) { return range.end; })),
    };
  }

  /* What a new comment would be on: the keyboard selection, else highlighted text, else the marked item. */
  function commentTarget(context) {
    var selected = selectedItems();
    var range;
    if (selected.length) {
      range = coveringRange(selected.map(itemRange));
    } else if (context.highlight) {
      range = context.highlight;
    } else {
      var item = markedItem("page");
      range = item && itemRange(item);
    }
    if (!range || !fileContent().slice(range.start, range.end).trim()) {
      return null;
    }
    return { start: range.start, end: range.end, quote: fileContent().slice(range.start, range.end) };
  }

  function setThreadsOpen(open) {
    state.threadsOpen = open;
    mainEl.classList.toggle("threads-closed", !open);
    if (!open && threadsEl.contains(document.activeElement)) {
      docEl.focus({ preventScroll: true });
    }
    if (!open && state.area === "threads" && !state.showResolved) {
      state.area = "page";
    }
    try {
      window.localStorage.setItem(THREADS_OPEN_KEY, String(open));
    } catch (error) {
      /* storage unavailable: the state lasts for this page only */
    }
    applyMarks();
  }

  function loadThreadsOpen() {
    try {
      return window.localStorage.getItem(THREADS_OPEN_KEY) !== "false";
    } catch (error) {
      return true;
    }
  }

  /* A click or a Tab into an area makes it current; typing in a box leaves the current area alone. */
  function noteArea(event) {
    if (isTextEntryTarget(event.target)) {
      return;
    }
    var area = ["page", "threads", "session"].filter(function (name) { return areaElement(name).contains(event.target); })[0];
    if (area && area !== state.area) {
      state.area = area;
      applyMarks();
    }
  }

  document.addEventListener("focusin", noteArea);
  document.addEventListener("mousedown", noteArea);

  /* ---- focus across redraws ----------------------------------------------------- */

  function focusableIn(container) {
    return Array.prototype.slice.call(container.querySelectorAll("button, a[href], textarea, input, [data-thread]"));
  }

  function focusSignature(node) {
    if (node.tagName === "TEXTAREA") {
      return node.dataset.key;
    }
    if (node.dataset.command) {
      var owner = node.closest("[data-message], [data-thread], [data-task], [data-heading]");
      var name = owner ? owner.dataset.message || owner.dataset.thread || owner.dataset.task || owner.dataset.heading : "";
      return node.dataset.command + "|" + name;
    }
    return node.tagName + "|" + (node.dataset.thread || (node.getAttribute("href") || "") + "|" + node.textContent);
  }

  /* Returns a function that puts focus back on the element, or on its replacement when the part of the
     page holding it has been drawn again. */
  function rememberFocus(node) {
    var containers = [docEl, threadsEl, resolvedListEl, $("thread-viewer-body"), $("toc"), $("tasks"),
      sessionMessagesEl, $("session-activity"), $("recycle-status")];
    var container = node && containers.filter(function (candidate) { return candidate !== node && candidate.contains(node); })[0];
    var signature = container ? focusSignature(node) : null;
    var index = container ? focusableIn(container).indexOf(node) : -1;
    return function () {
      if (!node || node === document.body) {
        if (document.activeElement) {
          document.activeElement.blur();
        }
      } else if (node.isConnected) {
        node.focus({ preventScroll: true });
      } else if (container) {
        var candidates = focusableIn(container);
        var signatures = candidates.map(focusSignature);
        var found = Segments.findRemembered(signatures, { signature: signature, index: index });
        if (signatures[found] === signature) {
          candidates[found].focus({ preventScroll: true });
        }
      }
    };
  }

  /* ---- popups, the filtered list and the key panel ------------------------------ */

  var chooserEl = $("chooser");
  var chooserFilterEl = $("chooser-filter");
  var chooserListEl = $("chooser-list");
  var keysEl = $("keys-panel");
  var keysToggleEl = $("keys-toggle");
  var chooser = { entries: [], shown: [], index: 0, restoreFocus: null };
  var restoreKeysFocus = null;

  /* The open popups, front one first. */
  function openPopups() {
    return [
      { element: chooserEl, close: closeChooser },
      { element: keysEl, close: closeKeys },
      { element: viewerEl, close: closeViewer },
      { element: agentsModalEl, close: function () { setAgentsModalOpen(false); } },
      { element: pickerEl, close: dismissPicker },
    ].filter(function (popup) { return !popup.element.hidden; });
  }

  function keepTabInside(popup, event) {
    var controls = Array.prototype.filter.call(
      popup.querySelectorAll("button:not(:disabled), a[href], input, textarea"),
      function (control) { return control.getClientRects().length > 0; }
    );
    if (!controls.length) {
      event.preventDefault();
      return;
    }
    var index = controls.indexOf(document.activeElement);
    var step = event.shiftKey ? -1 : 1;
    event.preventDefault();
    controls[index < 0 ? 0 : (index + step + controls.length) % controls.length].focus();
  }

  function selectEntry(index) {
    chooser.index = index;
    Array.prototype.forEach.call(chooserListEl.children, function (row, position) {
      row.setAttribute("aria-selected", String(position === index));
      if (position === index) {
        chooserFilterEl.setAttribute("aria-activedescendant", row.id);
        row.scrollIntoView({ block: "nearest" });
      }
    });
  }

  function chooseEntry(entry) {
    if (entry && !entry.reason) {
      closeChooser();
      entry.run();
    }
  }

  function renderChooser() {
    chooser.shown = Segments.filterByQuery(chooser.entries, chooserFilterEl.value, function (entry) { return entry.name; });
    chooserListEl.replaceChildren.apply(chooserListEl, chooser.shown.map(function (entry, index) {
      var props = { id: "chooser-row-" + index, role: "option", "aria-disabled": String(!!entry.reason) };
      if (entry.command) {
        props["data-command-id"] = entry.command;
      }
      var row = el("li", props,
        el("span", { class: "entry-name", text: entry.name }),
        entry.reason ? el("span", { class: "entry-reason", text: entry.reason }) : null,
        entry.key ? el("span", { class: "entry-key", text: entry.key }) : null);
      row.addEventListener("mousedown", function (event) { event.preventDefault(); });
      row.addEventListener("click", function () { chooseEntry(entry); });
      return row;
    }));
    selectEntry(Math.max(0, chooser.shown.findIndex(function (entry) { return !entry.reason; })));
  }

  /* Opens the list of {name, key, reason, command, run} entries with its filter focused; an entry with a
     reason is shown and cannot be chosen. */
  function openChooser(label, entries) {
    if (chooserEl.hidden) {
      chooser.restoreFocus = rememberFocus(document.activeElement);
    }
    chooser.entries = entries;
    chooserEl.hidden = false;
    chooserFilterEl.value = "";
    chooserFilterEl.placeholder = label;
    chooserFilterEl.setAttribute("aria-label", label);
    renderChooser();
    chooserFilterEl.focus();
  }

  function closeChooser() {
    chooserEl.hidden = true;
    chooser.restoreFocus();
  }

  chooserFilterEl.addEventListener("input", renderChooser);
  chooserFilterEl.addEventListener("keydown", function (event) {
    var stroke = Segments.keyStroke(event);
    var step = stroke === "ArrowDown" || stroke === "C-n" ? 1 : stroke === "ArrowUp" || stroke === "C-p" ? -1 : 0;
    if (step) {
      event.preventDefault();
      selectEntry(Segments.stepIndex(chooser.index, step, chooser.shown.length));
    } else if (stroke === "Enter") {
      event.preventDefault();
      chooseEntry(chooser.shown[chooser.index]);
    }
  });
  chooserEl.addEventListener("click", function (event) {
    if (event.target === chooserEl) {
      closeChooser();
    }
  });

  function showKey(key) {
    return key.replace("C-S-", "C-Shift-").replace("Escape", "Esc");
  }

  function showKeys(command) {
    return command.keys.map(showKey).join(", ");
  }

  function openKeys() {
    restoreKeysFocus = rememberFocus(document.activeElement);
    var rows = COMMANDS.filter(function (command) { return command.keys.length; })
      .map(function (command) { return [showKeys(command), command.name]; })
      .concat([
        ["C-n, C-p, Up, Down", "Move in the command list and the session picker"],
        ["Enter", "Choose in the command list and the session picker"],
        ["Tab", "Move between controls"],
        ["Arrows", "Resize the column or panel whose separator has focus"],
      ]);
    $("keys-body").replaceChildren(el("table", {}, el.apply(null, ["tbody", {}].concat(rows.map(function (row) {
      return el("tr", {}, el("th", { text: row[0] }), el("td", { text: row[1] }));
    })))));
    keysEl.hidden = false;
    keysToggleEl.setAttribute("aria-expanded", "true");
    placeUnder(keysEl, keysToggleEl);
    $("keys-dialog").focus();
  }

  function hideKeys() {
    keysEl.hidden = true;
    keysToggleEl.setAttribute("aria-expanded", "false");
  }

  function closeKeys() {
    hideKeys();
    restoreKeysFocus();
  }

  attachDropdown(keysEl, keysToggleEl, hideKeys);

  /* ---- commands ----------------------------------------------------------------- */

  var keyStatusTimer = null;

  /* Shows a short note in the header: a waiting key prefix or why a key did nothing. */
  function showKeyStatus(text, milliseconds) {
    clearTimeout(keyStatusTimer);
    $("key-status").textContent = text;
    if (text) {
      keyStatusTimer = setTimeout(function () { showKeyStatus(""); }, milliseconds);
    }
  }

  function copyText(text, button) {
    navigator.clipboard.writeText(text).then(function () {
      if (button) {
        button.textContent = "Copied";
        setTimeout(function () { button.textContent = "Copy"; }, 1500);
      } else {
        showKeyStatus("Copied", 2000);
      }
    }).catch(function (error) {
      updateBanner({ actionError: "Cannot copy: " + error.message });
    });
  }

  /* What a command acts from: the button pressed, if any, else what has focus and is highlighted. */
  function commandContext(button) {
    var focus = button || document.activeElement;
    return {
      origin: button || null,
      focus: focus,
      highlight: state.data ? readDocumentSelection() : null,
      field: focus && focus.tagName === "TEXTAREA" && focus.submitDraft ? focus : null,
    };
  }

  /* The element matching the selector that holds the pressed button, the focus or the page marker. */
  function targetIn(context, selector) {
    if (context.origin) {
      return context.origin.closest(selector);
    }
    var focus = context.focus;
    if (focus && focus !== docEl && docEl.contains(focus) && focus.closest(selector)) {
      return focus.closest(selector);
    }
    var marked = markedItem("page");
    return marked ? marked.closest(selector) : null;
  }

  function threadById(id) {
    return state.data.threads.filter(function (thread) { return thread.id === Number(id); })[0] || null;
  }

  function currentThread(context) {
    var from = context.origin || context.focus;
    var card = from && from.closest && from.closest("[data-thread]");
    if (!card && state.area === "threads") {
      card = markedItem("threads");
    }
    if (card && card.dataset.thread) {
      return threadById(card.dataset.thread);
    }
    if (state.focusedThread !== null && threadById(state.focusedThread)) {
      return threadById(state.focusedThread);
    }
    var item = markedItem("page");
    var span = item && item.querySelector("[data-threads]");
    return span ? threadById(span.dataset.threads.split(" ")[0]) : null;
  }

  function stepThread(step) {
    if (!state.showResolved) {
      setThreadsOpen(true);
    }
    var ids = Array.prototype.map.call(threadListEl().querySelectorAll("[data-thread]"), function (card) { return card.dataset.thread; });
    var marked = state.area === "threads" ? markedItem("threads") : null;
    var current = ids.indexOf(marked && marked.dataset.thread ? marked.dataset.thread : String(state.focusedThread));
    var id = ids[current < 0 && step < 0 ? ids.length - 1 : Segments.stepIndex(current, step, ids.length)];
    if (id === undefined) {
      return;
    }
    state.area = "threads";
    showInDocument(threadById(id));
    var items = areaItems("threads");
    markAt("threads", items, items.findIndex(function (item) { return item.dataset.thread === id; }));
  }

  function actOnMarked() {
    var area = currentArea();
    var item = markedItem(area);
    if (!item) {
      return;
    }
    if (area === "threads") {
      var box = item.querySelector("textarea");
      if (box) {
        box.focus();
      }
      return;
    }
    if (item.tagName === "H2" && item.parentElement.classList.contains("status-box")) {
      toggleStatusBox(item.parentElement);
      applyMarks();
      return;
    }
    var links = item.querySelectorAll("a[href]");
    if (links.length === 1) {
      links[0].click();
    } else if (links.length) {
      links[0].focus();
    }
  }

  function cancelComment() {
    // A redraw highlights the recorded selection again, which only suits text the person highlighted.
    if (state.commentFromMarks) {
      state.selection = null;
    }
    state.composing = false;
    delete state.texts["new"];
    renderAll();
    focusArea();
  }

  /* Closes the front popup or whatever else is open, else leaves the current text field. */
  function cancel(context) {
    var popup = openPopups()[0];
    var field = isTextEntryTarget(context.focus) ? context.focus : null;
    var emptyComposer = state.composing && !(state.texts["new"] || "").trim();
    if (popup) {
      popup.close();
    } else if (state.showResolved) {
      runCommand("resolved");
    } else if (state.finishRename) {
      state.finishRename(false);
    } else if (state.selectionAnchor) {
      endSelection();
    } else if (emptyComposer && (!field || field.dataset.key === "new")) {
      cancelComment();
    } else if (field) {
      var card = field.closest("[data-thread]");
      if (card) {
        state.area = "threads";
        state.marker.threads = rememberItem([card], 0);
        applyMarks();
      }
      field.blur();
      focusArea();
    }
  }

  function sendComments(context) {
    var field = context.field;
    var saved = field && field.value.trim() ? field.submitDraft() : null;
    Promise.resolve(saved).then(sendAllDrafts);
  }

  function draftField(context) {
    return context.origin ? context.origin.closest(".thread-card").querySelector("textarea") : context.field;
  }

  function saveDraft(context) {
    Promise.resolve(draftField(context).submitDraft()).then(function () {
      if (!context.origin && state.keyboardUsed && document.activeElement === document.body) {
        focusArea();
      }
    });
  }

  function drafts() {
    var found = [];
    state.data.threads.forEach(function (thread) {
      thread.messages.forEach(function (message) {
        if (message.state === "draft") {
          found.push({ thread: thread, message: message });
        }
      });
    });
    return found;
  }

  function deleteDraft(context) {
    var remove = function (id) { act("/api/messages/" + id + "/delete"); };
    if (context.origin) {
      remove(context.origin.closest("[data-message]").dataset.message);
      return;
    }
    var current = currentThread(context);
    var ordered = drafts().sort(function (a, b) { return Number(b.thread === current) - Number(a.thread === current); });
    openChooser("Delete which draft", ordered.map(function (draft) {
      return { name: "#" + draft.thread.id + " " + draft.message.body, run: function () { remove(draft.message.id); } };
    }));
  }

  function clearTask(context) {
    var clear = function (id) { act("/api/tasks/" + id + "/clear"); };
    if (context.origin) {
      clear(context.origin.closest("[data-task]").dataset.task);
      return;
    }
    openChooser("Clear which task", state.data.tasks.map(function (task) {
      return { name: task.text, run: function () { clear(task.id); } };
    }));
  }

  function toggleResolved(context) {
    state.showResolved = !state.showResolved;
    state.marker.threads = null;
    if (!state.showResolved && state.area === "threads" && !state.threadsOpen) {
      state.area = "page";
    }
    var focusWasInPanel = resolvedPanelEl.contains(context.focus);
    renderAll();
    if (state.showResolved && !context.origin) {
      state.area = "threads";
      state.keyboardUsed = true;
      applyMarks();
      focusArea();
    } else if (!state.showResolved && focusWasInPanel) {
      $("resolved-toggle").focus();
    }
  }

  function needsSession() {
    return state.data.session.state === "active" ? null : "The review is stopped";
  }

  function needsThread(context) {
    return currentThread(context) ? null : "No current thread";
  }

  /* Every action of the page, each defined once for its button, its keys and the command list.
     unavailable returns why the command cannot run now, or nothing; popup marks the commands whose
     keys still work while a popup is open. */
  var COMMANDS = [
    { id: "next-item", name: "Next paragraph, card or message", keys: ["n"], run: function () { moveMarker(1); } },
    { id: "previous-item", name: "Previous paragraph, card or message", keys: ["p"], run: function () { moveMarker(-1); } },
    { id: "next-section", name: "Next section", keys: ["N"], run: function () { moveSection(1); } },
    { id: "previous-section", name: "Previous section", keys: ["P"], run: function () { moveSection(-1); } },
    { id: "scroll-down", name: "Scroll down a line", keys: ["j"], run: function () { scrollByLine(1); } },
    { id: "scroll-up", name: "Scroll up a line", keys: ["k"], run: function () { scrollByLine(-1); } },
    { id: "top", name: "Go to the top", keys: ["a"], run: function () { goToEdge(false); } },
    { id: "bottom", name: "Go to the bottom", keys: ["e"], run: function () { goToEdge(true); } },
    { id: "next-area", name: "Move to the next area: page, threads, session", keys: ["o"], run: goToNextArea },
    { id: "act", name: "Act on the marked item: reply, fold or follow its link", keys: ["Enter"], run: actOnMarked },
    { id: "select", name: "Select from the current paragraph", keys: ["m"], run: startSelection },
    { id: "cancel", name: "Close or cancel, else leave the text field", keys: ["C-g", "Escape"], popup: true, run: cancel },
    { id: "comment", name: "Comment on the selection or paragraph", keys: ["c"],
      unavailable: function (context) { return needsSession() || (commentTarget(context) ? null : "Mark a paragraph first (n)"); },
      run: function (context) {
        state.commentFromMarks = selectedItems().length > 0 || !context.highlight;
        state.selection = commentTarget(context);
        startComment();
      } },
    { id: "comment-highlighted", name: "Comment on the highlighted text", keys: ["C-o"],
      unavailable: function () { return commentButton.hidden || state.composing ? "No text is highlighted" : null; },
      run: function () {
        state.commentFromMarks = false;
        startComment();
      } },
    { id: "write-general", name: "Write a general message", keys: [], unavailable: needsSession,
      run: function () {
        state.showResolved = false;
        setThreadsOpen(true);
        renderAll();
        threadsEl.querySelector('[data-key="general"]').focus();
      } },
    { id: "save-draft", name: "Save the draft being typed", keys: ["C-Enter"], popup: true,
      unavailable: function (context) {
        var field = draftField(context);
        return needsSession() || (field && field.value.trim() ? null : "No draft is being typed");
      },
      run: saveDraft },
    { id: "cancel-comment", name: "Cancel the new comment", keys: [],
      unavailable: function () { return state.composing ? null : "No new comment is open"; },
      run: cancelComment },
    { id: "send", name: "Send comments", keys: ["C-c C-c", "C-S-Enter"], popup: true,
      unavailable: function (context) {
        var typed = context.field && context.field.value.trim();
        return needsSession() || (typed || state.data.draft_count ? null : "No drafts to send");
      },
      run: sendComments },
    { id: "delete-draft", name: "Delete a draft", keys: [],
      unavailable: function () { return drafts().length ? null : "There are no drafts"; },
      run: deleteDraft },
    { id: "resolve-thread", name: "Resolve or reopen the current thread", keys: [],
      unavailable: function (context) { return needsSession() || needsThread(context); },
      run: function (context) {
        var thread = currentThread(context);
        act("/api/threads/" + thread.id + (thread.status === "resolved" ? "/reopen" : "/resolve"));
      } },
    { id: "show-thread", name: "Show the current thread's text in the page", keys: [], unavailable: needsThread,
      run: function (context) { showInDocument(currentThread(context)); } },
    { id: "next-thread", name: "Next comment thread", keys: ["]"], run: function () { stepThread(1); } },
    { id: "previous-thread", name: "Previous comment thread", keys: ["["], run: function () { stepThread(-1); } },
    { id: "thread-viewer", name: "Open the thread viewer or step to the next thread", keys: ["C-l"], popup: true, run: stepViewer },
    { id: "resolved", name: "Show or hide resolved threads", keys: [], run: toggleResolved },
    { id: "toggle-threads", name: "Show or hide the comment threads", keys: ["d"], run: function () { setThreadsOpen(!state.threadsOpen); } },
    { id: "reset-threads-width", name: "Reset the comment column width", keys: [], run: resetThreadsWidth },
    { id: "toggle-contents", name: "Show or hide contents", keys: ["t"], run: function () { setTocOpen(!tocOpen); } },
    { id: "show-changes", name: "Show or hide changes", keys: [],
      run: function () {
        state.showChanges = !state.showChanges;
        state.marker.page = null;
        state.selectionAnchor = null;
        renderAll();
      } },
    { id: "removed-words", name: "Show or hide removed words", keys: [],
      unavailable: function () { return state.showChanges ? null : "Changes are not shown"; },
      run: function () { $("show-removed").click(); } },
    { id: "fold-box", name: "Fold or unfold the current box", keys: [],
      unavailable: function (context) { return targetIn(context, ".status-box") ? null : "No current box"; },
      run: function (context) {
        toggleStatusBox(targetIn(context, ".status-box"));
        applyMarks();
      } },
    { id: "dismiss-item", name: "Dismiss the current item", keys: [],
      unavailable: function (context) { return targetIn(context, ".status-item") ? needsSession() : "No current item"; },
      run: function (context) { dismissStatusItem(targetIn(context, ".status-item")); } },
    { id: "code-mode", name: "Comment on the current code block, or finish", keys: [],
      unavailable: function (context) { return targetIn(context, ".code-block") ? null : "No current code block"; },
      run: function (context) { toggleCodeBlock(targetIn(context, ".code-block")); } },
    { id: "clear-task", name: "Clear a task", keys: [],
      unavailable: function () { return (state.data.tasks || []).length ? null : "There are no tasks"; },
      run: clearTask },
    { id: "clear-done", name: "Clear done tasks", keys: [],
      unavailable: function () {
        return (state.data.tasks || []).some(function (task) { return task.state === "done"; }) ? null : "No task is done";
      },
      run: function () { act("/api/tasks/clear-done"); } },
    { id: "sessions", name: "Open the session picker", keys: ["b", "C-x C-b"], popup: true,
      run: function (context) {
        if (!picker.open) {
          openPicker();
        } else if (context.origin === pickerToggleEl) {
          dismissPicker();
        } else {
          pickerFilterEl.focus();
        }
      } },
    { id: "rename", name: "Rename the session", keys: [], run: startRename },
    { id: "copy-session-id", name: "Copy the session ID", keys: [],
      unavailable: function () { return claudeSessionId ? null : "There is no session ID"; },
      run: function (context) { copyText(claudeSessionId, context.origin); } },
    { id: "commit", name: "Commit the file", keys: [],
      unavailable: function () { return needsSession() || (state.data.file.ok ? null : "The file cannot be read"); },
      run: function () { act("/api/commit", { sha: state.data.file.sha }); } },
    { id: "stop", name: "Stop the review", keys: [], unavailable: needsSession,
      run: function () {
        if (window.confirm("Stop the review? The agent is told the review is over and no more changes are accepted.")) {
          act("/api/stop");
        }
      } },
    { id: "recycle", name: "Recycle the Claude Code session", keys: [],
      unavailable: function () {
        if (!recycleButtonEl.hidden) {
          return null;
        }
        return recycleSession.recycle ? "A handover is in progress" : "No session can be recycled";
      },
      run: function () {
        if (window.confirm("Recycle this session? Claude writes a handover, this session ends and a fresh one continues from it.")) {
          act("/api/recycle");
        }
      } },
    { id: "cancel-recycle", name: "Cancel the recycle", keys: [],
      unavailable: function () {
        return recycleStatusEl.querySelector('[data-command="cancel-recycle"]') ? null : "No recycle to cancel";
      },
      run: function () {
        post("/api/recycle/cancel").catch(function (error) { updateBanner({ actionError: error.message }); });
      } },
    { id: "copy-recycle", name: "Copy the recycle command", keys: [],
      unavailable: function () { return recycleCommand(recycleSession) ? null : "There is no command to copy"; },
      run: function (context) { copyText(recycleCommand(recycleSession), context.origin); } },
    { id: "session-panel", name: "Collapse or expand the session panel", keys: [],
      unavailable: function () { return sessionPanelEl.hidden ? "There is no session panel" : null; },
      run: function () {
        toggleSession();
        state.area = currentArea();
        applyMarks();
      } },
    { id: "agents", name: "Show or hide sub-agents", keys: [],
      unavailable: function () { return agentsToggleEl.hidden ? "There is no session to list them from" : null; },
      run: function () { setAgentsModalOpen(agentsModalEl.hidden); } },
    { id: "commands", name: "Show the commands", keys: ["x", "M-x"], popup: true,
      run: function (context) {
        openChooser("Command", COMMANDS.map(function (command) {
          return {
            command: command.id,
            name: command.name,
            key: showKeys(command),
            reason: command.unavailable ? command.unavailable(context) : null,
            run: function () {
              var fresh = commandContext();
              fresh.highlight = context.highlight;
              runCommand(command.id, fresh);
            },
          };
        }));
      } },
    { id: "keys", name: "Show all the keys", keys: ["?"], popup: true,
      run: function (context) {
        if (keysEl.hidden) {
          openKeys();
        } else if (context.origin === keysToggleEl) {
          closeKeys();
        } else {
          $("keys-dialog").focus();
        }
      } },
  ];

  function commandById(id) {
    return COMMANDS.filter(function (command) { return command.id === id; })[0];
  }

  function runCommand(id, context) {
    if (!state.data) {
      return;
    }
    var command = commandById(id);
    var from = context || commandContext();
    var reason = command.unavailable && command.unavailable(from);
    if (reason) {
      showKeyStatus(reason, 3000);
      return;
    }
    command.run(from);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("button[data-command]");
    if (button) {
      runCommand(button.dataset.command, commandContext(button));
    }
  });

  /* ---- keys --------------------------------------------------------------------- */

  var PREFIX_MILLISECONDS = 2000;
  var CONTROLS = "button, a[href], input, textarea, select, summary, [role=button], [role=separator]";
  var pendingPrefix = null;
  var prefixTimer = null;

  function setPendingPrefix(prefix) {
    clearTimeout(prefixTimer);
    pendingPrefix = prefix;
    showKeyStatus(prefix ? prefix + " …" : "", PREFIX_MILLISECONDS);
    if (prefix) {
      prefixTimer = setTimeout(function () { setPendingPrefix(null); }, PREFIX_MILLISECONDS);
    }
  }

  /* Capturing on the window, so a bound key is handled once and reaches nothing else. */
  window.addEventListener("keydown", function (event) {
    if (!state.data) {
      return;
    }
    var popup = openPopups()[0];
    if (popup && event.key === "Tab") {
      keepTabInside(popup.element, event);
      return;
    }
    var stroke = Segments.keyStroke(event);
    if (!stroke) {
      if (pendingPrefix && event.metaKey && event.key !== "Meta") {
        setPendingPrefix(null);
      }
      return;
    }
    var focus = document.activeElement;
    var typing = isTextEntryTarget(focus) && !(stroke === "C-l" && viewerEl.contains(focus));
    var prefix = pendingPrefix;
    if (prefix) {
      setPendingPrefix(null);
    }
    var match = Segments.matchKey(COMMANDS, prefix, stroke, typing);
    if (!match) {
      if (prefix && (!typing || /^C-|^Escape$/.test(stroke))) {
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }
    if (match.id && ((popup && !commandById(match.id).popup) || (match.id === "act" && focus.closest(CONTROLS)))) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (match.prefix) {
      setPendingPrefix(match.prefix);
    } else {
      runCommand(match.id);
    }
  }, true);

  state.threadsOpen = loadThreadsOpen();
  setThreadsOpen(state.threadsOpen);
})();
