/* Review browser: shows the rendered Markdown with comment threads, and the source with live word
   changes on demand.
   Drafts stay on the server until Send; polling never replaces what the person is typing or selecting. */
(function () {
  "use strict";

  var POLL_MILLISECONDS = 1200;
  var SESSION_POLL_MILLISECONDS = 3000;
  var QUOTE_PREVIEW_CHARS = 240;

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

  function showBanner(message, isError) {
    var banner = $("banner");
    banner.hidden = !message;
    banner.textContent = message || "";
    banner.className = isError ? "error" : "";
  }

  /* ---- server calls ------------------------------------------------------------ */

  var APP_ROUTE_PREFIX = "/_idea-review";
  var DOCUMENT_QUERY = "doc=" + encodeURIComponent(decodeURIComponent(location.pathname.slice(1)));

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
        showBanner("");
        if (after) {
          after(payload);
        }
        return refresh(true);
      })
      .catch(function (error) {
        showBanner(error.message, true);
        return refresh(true);
      });
  }

  function refresh(force) {
    var since = force || !state.token ? "" : "&since=" + encodeURIComponent(state.token);
    return fetch(APP_ROUTE_PREFIX + "/api/state?" + DOCUMENT_QUERY + since)
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          throw new Error(payload.error.message);
        }
        if (state.data && state.data.connectionLost) {
          showBanner("");
          state.data.connectionLost = false;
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
        showBanner("Cannot reach the review server: " + error.message, true);
        if (state.data) {
          state.data.connectionLost = true;
        }
      });
  }

  function poll() {
    refresh(false).then(function () { setTimeout(poll, POLL_MILLISECONDS); });
  }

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
      var target = node.type === "link" && !node.image ? Markdown.linkAttributes(node.href, location.href) : null;
      if (target) {
        tag = "a";
        props = { class: "link", href: target.href, target: target.target, rel: target.rel, title: node.href, draggable: "false" };
      }
      var wrapper = el(tag, props);
      appendInline(wrapper, node.children, context);
      parent.append(wrapper);
    });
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
    var toggle = el("button", { class: "code-toggle", type: "button", text: showPlain ? "Done" : "Comment" });
    toggle.addEventListener("click", function () {
      var nowPlain = !colored.hidden;
      state.plainCodeBlocks[key] = nowPlain;
      colored.hidden = nowPlain;
      plain.hidden = !nowPlain;
      toggle.textContent = nowPlain ? "Done" : "Comment";
    });
    parent.append(el("div", { class: "code-block" }, colored, plain, toggle));
  }

  var STATUS_PAGE_FILE = "STATUS.md";
  var NEEDS_INPUT_HEADING = "Needs your input";
  var RIGHT_NOW_HEADING = "Right now";
  var DISMISSED_KEY_PREFIX = "idea-review.statusItemDismissed:";

  var STATUS_COLLAPSED_KEY_PREFIX = "idea-review.statusBoxCollapsed:";

  function statusBoxStorageKey(heading) {
    return STATUS_COLLAPSED_KEY_PREFIX + decodeURIComponent(location.pathname.slice(1)) + ":" + heading;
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

  /* Adds the chevron button that collapses a box down to its heading row. The collapsed state is
     remembered per page file and heading text, so it survives every re-render of the document. */
  function addStatusBoxToggle(section, heading) {
    var toggle = el("button", { class: "status-box-toggle", type: "button" });
    function show(collapsed) {
      section.classList.toggle("collapsed", collapsed);
      toggle.textContent = collapsed ? "\u25B8" : "\u25BE";
      toggle.setAttribute("aria-expanded", String(!collapsed));
      toggle.setAttribute("aria-label", (collapsed ? "Expand section: " : "Collapse section: ") + heading);
    }
    show(loadStatusBoxCollapsed(heading));
    toggle.addEventListener("mousedown", function (event) { event.preventDefault(); });
    toggle.addEventListener("click", function () {
      var collapsed = !section.classList.contains("collapsed");
      show(collapsed);
      saveStatusBoxCollapsed(heading, collapsed);
    });
    section.append(toggle);
  }

  function statusItemDismissedKey(heading) {
    return DISMISSED_KEY_PREFIX + decodeURIComponent(location.pathname.slice(1)) + ":" + heading;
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

  /* Adds the dismiss control to an item. Clicking it files a general draft comment saying the item
     was dismissed, and only once the server accepts that comment is the item hidden and remembered. */
  function addStatusItemDismiss(item, heading) {
    var button = el("button", {
      class: "status-item-dismiss",
      type: "button",
      text: "\u00D7",
      "aria-label": "Dismiss: " + heading,
      title: "Dismiss",
    });
    button.addEventListener("mousedown", function (event) { event.preventDefault(); });
    button.addEventListener("click", function () {
      button.disabled = true;
      post("/api/general-threads", { body: "Dismissed: " + heading })
        .then(function () {
          showBanner("");
          saveStatusItemDismissed(heading);
          item.hidden = true;
          return refresh(true);
        })
        .catch(function (error) {
          button.disabled = false;
          showBanner(error.message, true);
        });
    });
    item.append(button);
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
    area.addEventListener("keydown", function (event) {
      var action = Segments.enterKeyAction(event);
      if (action === "save-draft") {
        event.preventDefault();
        submit();
      } else if (action === "send-all") {
        event.preventDefault();
        event.stopPropagation();
        if (state.data.session.state === "active") {
          Promise.resolve(submit()).then(sendAllDrafts);
        }
      }
    });
    return area;
  }

  function renderMessage(message) {
    var meta = el("div", { class: "meta" }, el("strong", { text: message.author === "agent" ? "Agent" : "You" }));
    if (message.state === "draft") {
      meta.append(el("span", { class: "badge draft", text: "Draft · only you can see this" }));
      meta.append(
        el("button", {
          type: "button",
          class: "link",
          text: "Delete",
          onclick: function () { act("/api/messages/" + message.id + "/delete"); },
        })
      );
    }
    return el("div", { class: "message " + message.author }, meta, el("p", { class: "body", text: message.body }));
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
      { class: "thread-card" + (thread.id === state.focusedThread ? " focused" : ""), "data-thread": String(thread.id) },
      badges
    );
    if (!thread.general) {
      var quote = thread.quote.length > QUOTE_PREVIEW_CHARS ? thread.quote.slice(0, QUOTE_PREVIEW_CHARS) + "…" : thread.quote;
      card.append(el("blockquote", { text: quote, onclick: function () { showInDocument(thread); } }));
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
          el("button", {
            type: "button",
            class: "primary",
            text: "Add reply draft",
            onclick: submitReply,
          }),
          el("button", {
            type: "button",
            class: thread.status === "resolved" ? "" : "resolve",
            text: thread.status === "resolved" ? "Reopen" : "Resolve",
            onclick: function () { act("/api/threads/" + thread.id + (thread.status === "resolved" ? "/reopen" : "/resolve")); },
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
        el("button", {
          type: "button",
          class: "primary",
          text: "Add draft",
          onclick: submitComment,
        }),
        el("button", {
          type: "button",
          text: "Cancel",
          onclick: function () {
            state.composing = false;
            delete state.texts["new"];
            renderAll();
          },
        })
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
      el("div", { class: "row" }, el("button", { type: "button", class: "primary", text: "Add draft", onclick: submitMessage }))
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
    if (!active) {
      showBanner("This review is stopped. Restart the server with --resume to accept changes again.", false);
    }
  }

  var claudeSessionId = null;

  function buildSessionIdRow() {
    var copyButton = el("button", { type: "button", class: "session-id-copy", text: "Copy" });
    // Keeps focus in the rename field so clicking Copy does not trigger its save-on-blur.
    copyButton.addEventListener("mousedown", function (event) { event.preventDefault(); });
    copyButton.addEventListener("click", function () {
      navigator.clipboard.writeText(claudeSessionId).then(function () {
        copyButton.textContent = "Copied";
        setTimeout(function () { copyButton.textContent = "Copy"; }, 1500);
      });
    });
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
    var nameEl = $("file-name");
    var input = el("input", { type: "text", class: "rename-input", maxlength: "200" });
    input.value = state.data.session.name || nameEl.textContent;
    var idRow = claudeSessionId ? buildSessionIdRow() : null;
    var finished = false;
    function finish(save) {
      if (finished) {
        return;
      }
      finished = true;
      state.renamingSession = false;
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
      } else if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("blur", function () { finish(true); });
    nameEl.hidden = true;
    nameEl.after(input);
    if (idRow) {
      input.after(idRow);
    }
    input.focus();
    input.select();
  }

  $("file-name").addEventListener("click", startRename);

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
  $("thread-viewer-close").addEventListener("click", closeViewer);

  /* Ctrl+L opens the viewer and then steps through the unresolved threads; Escape closes it. Typing elsewhere is left alone. */
  document.addEventListener("keydown", function (event) {
    if (!state.data) {
      return;
    }
    if (event.key === "Escape" && state.viewer.open) {
      event.preventDefault();
      closeViewer();
      return;
    }
    var plainCtrlL = event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "l";
    if (!plainCtrlL) {
      return;
    }
    var active = document.activeElement;
    if (isTextEntryTarget(active) && !viewerEl.contains(active)) {
      return;
    }
    event.preventDefault();
    stepViewer();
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
  function startComment() {
    if (!state.selection) {
      return;
    }
    state.composing = true;
    commentButton.hidden = true;
    renderAll();
    var area = threadsEl.querySelector('[data-key="new"]');
    if (area) {
      area.focus();
    }
  }

  commentButton.addEventListener("click", startComment);

  function isTextEntryTarget(target) {
    return !!target && !!target.closest && !!target.closest("input, textarea, [contenteditable]:not([contenteditable=false])");
  }

  /* Ctrl-O comments on the highlighted document text whenever the Comment button is showing. */
  document.addEventListener("keydown", function (event) {
    var plainCtrlO = event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "o";
    if (!plainCtrlO || isTextEntryTarget(document.activeElement) || state.composing || commentButton.hidden) {
      return;
    }
    event.preventDefault();
    startComment();
  });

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
    renderAll();
    var card = document.querySelector('[data-thread="' + state.focusedThread + '"]');
    if (card) {
      card.scrollIntoView({ block: "nearest" });
    }
  });

  $("send").addEventListener("click", function () { act("/api/send"); });

  function sendAllDrafts() {
    if (!$("send").disabled) {
      act("/api/send");
    }
  }

  document.addEventListener("keydown", function (event) {
    if (Segments.enterKeyAction(event) === "send-all") {
      event.preventDefault();
      sendAllDrafts();
    }
  });
  $("commit").addEventListener("click", function () {
    if (state.data && state.data.file.ok) {
      act("/api/commit", { sha: state.data.file.sha });
    }
  });
  $("stop").addEventListener("click", function () {
    if (window.confirm("Stop the review? The agent is told the review is over and no more changes are accepted.")) {
      act("/api/stop");
    }
  });
  $("show-changes").addEventListener("click", function () {
    state.showChanges = !state.showChanges;
    renderAll();
  });
  $("show-removed").addEventListener("change", function (event) {
    state.showRemoved = event.target.checked;
    renderAll();
  });
  $("resolved-toggle").addEventListener("click", function () {
    state.showResolved = !state.showResolved;
    renderAll();
  });
  $("resolved-close").addEventListener("click", function () {
    state.showResolved = false;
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

  function setAgentsModalOpen(open) {
    agentsModalEl.hidden = !open;
    agentsToggleEl.setAttribute("aria-expanded", String(open));
  }

  agentsToggleEl.addEventListener("click", function () { setAgentsModalOpen(agentsModalEl.hidden); });
  $("agents-close").addEventListener("click", function () { setAgentsModalOpen(false); });
  agentsModalEl.addEventListener("click", function (event) {
    if (event.target === agentsModalEl) {
      setAgentsModalOpen(false);
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !agentsModalEl.hidden) {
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

  function copyButtonFor(text) {
    var button = el("button", { type: "button", text: "Copy" });
    button.addEventListener("click", function () {
      navigator.clipboard.writeText(text).then(function () {
        button.textContent = "Copied";
        setTimeout(function () { button.textContent = "Copy"; }, 1500);
      });
    });
    return button;
  }

  function cancelRecycleButton() {
    var button = el("button", { type: "button", text: "Cancel" });
    button.addEventListener("click", function () {
      post("/api/recycle/cancel").catch(function (error) { showBanner(error.message, true); });
    });
    return button;
  }

  /* Rebuilt only when what it shows changes, so a Copy button keeps its "Copied" label between polls. */
  function renderRecycle(payload) {
    var key = [payload.enabled, payload.recycle, payload.claudec, payload.sessionId].join("|");
    if (key === recycleKey) {
      return;
    }
    recycleKey = key;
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
      var command = "claudes-from " + payload.sessionId;
      recycleStatusEl.replaceChildren(
        "Handed over. Quit Claude, then paste this into a terminal in the same folder:",
        el("code", { text: command }),
        copyButtonFor(command),
        cancelRecycleButton());
    }
  }

  function renderRecycleServerGone() {
    if (recycleHandedOverToClaudec) {
      recycleKey = null;
      recycleStatusEl.replaceChildren("Waiting for the new session…");
    }
  }

  recycleButtonEl.addEventListener("click", function () {
    if (window.confirm("Recycle this session? Claude writes a handover, this session ends and a fresh one continues from it.")) {
      act("/api/recycle");
    }
  });

  function pollSession() {
    fetch(APP_ROUTE_PREFIX + "/api/session")
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) {
          return;
        }
        renderClaudeStatus(payload.claudeState);
        renderRecycle(payload);
        claudeSessionId = payload.sessionId || null;
        if (payload.enabled) {
          sessionPanelEl.hidden = false;
          renderSession(payload);
          renderSubagents(payload.subagents || []);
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
      toggleSession();
    }
  });

  sessionHeadEl.addEventListener("keydown", function (event) {
    if ((event.key === "Enter" || event.key === " ") && event.target === sessionHeadEl) {
      event.preventDefault();
      toggleSession();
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
    var item = el("li", { class: task.state }, box, markdownBody("task-text markdown", task.text));
    if (task.state === "needs_input") {
      item.append(el("span", { class: "needs-you", text: "needs you", title: "Claude is waiting for your input" }));
    }
    item.append(
      el("button", {
        class: "task-clear",
        type: "button",
        title: "Clear this task",
        "aria-label": "Clear task",
        onclick: function () { act("/api/tasks/" + task.id + "/clear"); },
      }, "×")
    );
    return item;
  }

  function renderTasks(data) {
    var tasks = data.tasks || [];
    var clearDone = el("button", { type: "button", text: "Clear done", onclick: function () { act("/api/tasks/clear-done"); } });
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

  tocToggleEl.addEventListener("click", function () { setTocOpen(!tocOpen); });
  document.addEventListener("keydown", function (event) {
    var typing = event.target.closest && event.target.closest("input, textarea, select, [contenteditable]");
    if (event.key.toLowerCase() !== "t" || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || typing) {
      return;
    }
    event.preventDefault();
    setTocOpen(!tocOpen);
  });

  setTocOpen(tocOpen);

  document.addEventListener("keydown", function (event) {
    if (event.key.toLowerCase() !== "s" || !event.ctrlKey) {
      return;
    }
    event.preventDefault();
    $("send").click();
  });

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
})();
