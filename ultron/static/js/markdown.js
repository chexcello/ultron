/* Small, safe Markdown subset for locally generated assistant messages. */

(() => {
  const inlinePattern = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_|~~[^~]+~~|\+\+[^+]+\+\+|!\[[^\]]*\]\((?:https?:\/\/|\/)[^)\s]+\)|\[[^\]]+\]\((?:https?:\/\/|\/)[^)\s]+\)|\[S\d+\])/g;
  const blockPattern = /^(#{1,6}\s|```|>\s?|(?:[-*+]\s|\d+\.\s)|(?:---+|___+|\*\*\*+)$|:::(?:left|center|right)$|\s*\|.*\|\s*$)/;

  const languageAliases = {
    js: "javascript", jsx: "javascript", mjs: "javascript", cjs: "javascript",
    ts: "typescript", tsx: "typescript", py: "python", pyw: "python",
    sh: "bash", zsh: "bash", shell: "bash", console: "bash",
    yml: "yaml", htm: "html", xhtml: "html", md: "markdown",
    rb: "ruby", rs: "rust", golang: "go", csharp: "csharp", cs: "csharp",
  };
  const keywordSets = {
    javascript: "as async await break case catch class const continue debugger default delete do else export extends finally for from function get if import in instanceof let new of return set static super switch this throw try typeof var void while with yield",
    typescript: "abstract any as asserts async await bigint boolean break case catch class const constructor continue debugger declare default delete do else enum export extends finally for from function get if implements import in infer instanceof interface is keyof let module namespace never new null number object of package private protected public readonly require return set static string super switch symbol this throw try type typeof undefined unique unknown var void while with yield",
    python: "and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield match case",
    bash: "case coproc do done elif else esac export fi for function if in select then time until while",
    json: "true false null",
    html: "doctype",
    css: "important",
    sql: "add all alter and as asc begin between by case cast check column commit constraint create cross current_date current_time database default delete desc distinct drop else end exists false foreign from full group having in index inner insert into is join key left like limit not null offset on or order outer primary references right rollback select set table then true union unique update values view when where",
    rust: "as async await bool break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return Self self static struct super trait true type unsafe use where while",
    go: "break case chan const continue default defer else fallthrough for func go goto if import interface map package range return select struct switch type var",
    java: "abstract assert boolean break byte case catch char class const continue default do double else enum extends final finally float for if implements import instanceof int interface long native new package private protected public return short static strictfp super switch synchronized this throw throws transient try void volatile while",
    csharp: "abstract as async await base bool break byte case catch char checked class const continue decimal default delegate do double else enum event explicit extern false finally fixed float for foreach goto if implicit in int interface internal is lock long namespace new null object operator out override params private protected public readonly ref return sbyte sealed short sizeof stackalloc static string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using virtual void volatile while",
    ruby: "alias and begin break case class def defined do else elsif end ensure false for if in module next nil not or redo rescue retry return self super then true undef unless until when while yield",
    yaml: "true false null yes no on off",
    toml: "true false",
    markdown: "",
  };
  const builtinSets = {
    javascript: "Array BigInt Boolean Date Error JSON Map Math Number Object Promise Proxy Reflect RegExp Set String Symbol WeakMap WeakSet console document globalThis navigator window alert fetch parseInt parseFloat setInterval setTimeout undefined NaN Infinity",
    typescript: "Array BigInt Boolean Date Error JSON Map Math Number Object Promise Proxy Reflect RegExp Set String Symbol WeakMap WeakSet console document globalThis navigator window alert fetch parseInt parseFloat setInterval setTimeout undefined NaN Infinity",
    python: "abs all any ascii bin bool breakpoint bytearray bytes callable chr classmethod compile complex delattr dict dir divmod enumerate eval filter float format frozenset getattr hasattr hash help hex id input int isinstance issubclass iter len list locals map max memoryview min next object oct open ord pow print property range repr reversed round set setattr slice sorted staticmethod str sum super tuple type vars zip",
    bash: "cd echo eval exec exit export printf pwd read set shift source test trap unset",
    sql: "avg count max min sum coalesce concat lower upper now",
    go: "append cap close complex copy delete imag len make new panic print println real recover",
    rust: "assert assert_eq assert_ne dbg drop format matches panic print println vec write writeln",
  };
  const knownLanguages = new Set(Object.keys(keywordSets));
  const normalizeLanguage = (language) => {
    const value = (language || "").toLowerCase();
    return languageAliases[value] || value;
  };

  const highlightCode = (code, language) => {
    if (!knownLanguages.has(language)) return document.createTextNode(code);
    const keywords = new Set((keywordSets[language] || "").split(/\s+/).filter(Boolean));
    const builtins = new Set((builtinSets[language] || "").split(/\s+/).filter(Boolean));
    const scanner = /(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|`(?:\\.|[^`\\])*`|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')|(?:\/\*[\s\S]*?(?:\*\/|$)|<!--[\s\S]*?(?:-->|$)|\/\/[^\n]*|--[^\n]*|#[^\n]*)|(?:\d+(?:\.\d+)?(?:e[+-]?\d+)?n?)|(?:[A-Za-z_$][\w$]*)|(?:===|!==|=>|==|!=|<=|>=|\+\+|--|&&|\|\||\?\?|\*\*|\.\.\.|[-+*/%=&|^!~<>?:])|(?:\s+)|./g;
    const fragment = document.createDocumentFragment();
    let match;
    while ((match = scanner.exec(code))) {
      const token = match[0];
      let kind = "";
      if (/^(?:\"|')/.test(token) || token.startsWith("`")) kind = "string";
      else if (/^\d/.test(token)) kind = "number";
      else if (/^[A-Za-z_$]/.test(token)) {
        if ((language === "json" && /^(?:true|false|null)$/.test(token)) || /^(?:true|false|null|undefined|None|True|False|nil|NaN|Infinity)$/.test(token)) kind = "literal";
        else if (keywords.has(token)) kind = "keyword";
        else if (builtins.has(token)) kind = "builtin";
        else if (/^[A-Z][A-Z0-9_]*$/.test(token)) kind = "constant";
        else if (/^[A-Z]/.test(token) || /^(?:string|number|boolean|void|unknown|never|any|int|float|double|char|byte|bool|str|Self)$/.test(token)) kind = "type";
        else if (/^\s*\(/.test(code.slice(scanner.lastIndex))) kind = "function";
      } else if (/^(?:\/\/|\/\*|#|--|<!--)/.test(token)) {
        const isComment = token.startsWith("//") || token.startsWith("/*")
          || (token.startsWith("#") && /^(?:python|bash|ruby|yaml|toml)$/.test(language))
          || (token.startsWith("--") && language === "sql")
          || (token.startsWith("<!--") && language === "html");
        if (isComment) {
          const end = token.startsWith("/*") ? "*/" : token.startsWith("<!--") ? "-->" : "\n";
          let comment = token;
          if (end !== "\n" && !token.endsWith(end)) {
            const rest = code.slice(scanner.lastIndex);
            const endIndex = rest.indexOf(end);
            if (endIndex >= 0) {
              comment += rest.slice(0, endIndex + end.length);
              scanner.lastIndex += endIndex + end.length;
            } else {
              comment += rest;
              scanner.lastIndex = code.length;
            }
          } else if (end === "\n") {
            const rest = code.slice(scanner.lastIndex);
            const endIndex = rest.indexOf("\n");
            if (endIndex >= 0) {
              comment += rest.slice(0, endIndex);
              scanner.lastIndex += endIndex;
            } else {
              comment += rest;
              scanner.lastIndex = code.length;
            }
          }
          const span = document.createElement("span");
          span.className = "syntax-comment";
          span.textContent = comment;
          fragment.appendChild(span);
          continue;
        }
      } else if (/^(?:===|!==|=>|==|!=|<=|>=|\+\+|--|&&|\|\||\?\?|\*\*|\.\.\.|[-+*/%=&|^!~<>?:])$/.test(token)) kind = "operator";

      if (kind) {
        const span = document.createElement("span");
        span.className = `syntax-${kind}`;
        span.textContent = token;
        fragment.appendChild(span);
      } else {
        fragment.appendChild(document.createTextNode(token));
      }
    }
    return fragment;
  };

  const appendInline = (parent, text, options = {}) => {
    let cursor = 0;
    for (const match of text.matchAll(inlinePattern)) {
      if (match.index > cursor) {
        parent.appendChild(document.createTextNode(text.slice(cursor, match.index)));
      }
      const token = match[0];
      let node;
      if (token.startsWith("`")) {
        node = document.createElement("code");
        node.textContent = token.slice(1, -1);
      } else if (token.startsWith("**") || token.startsWith("__")) {
        node = document.createElement("strong");
        node.textContent = token.slice(2, -2);
      } else if (token.startsWith("*") || token.startsWith("_")) {
        node = document.createElement("em");
        node.textContent = token.slice(1, -1);
      } else if (token.startsWith("~~")) {
        node = document.createElement("del");
        node.textContent = token.slice(2, -2);
      } else if (token.startsWith("++")) {
        node = document.createElement("u");
        node.textContent = token.slice(2, -2);
      } else if (/^!\[/.test(token)) {
        const parts = token.match(/^!\[([^\]]*)\]\(((?:https?:\/\/|\/)[^)\s]+)\)$/);
        if (parts && options.images !== false) {
          const img = document.createElement("img");
          img.src = parts[2];
          img.alt = parts[1] || "";
          img.loading = "lazy";
          node = img;
        } else {
          node = document.createTextNode(token);
        }
      } else if (/^\[S\d+\]$/.test(token) && options.citations) {
        node = document.createElement("a");
        node.textContent = token;
        node.href = `#source-${token.slice(1, -1).toLowerCase()}`;
        node.className = "research-citation";
      } else if (/^\[S\d+\]$/.test(token)) {
        node = document.createTextNode(token);
      } else {
        const parts = token.match(/^\[([^\]]+)\]\(((?:https?:\/\/|\/)[^)\s]+)\)$/);
        if (parts) {
          if (options.links === false) {
            node = document.createTextNode(parts[1]);
          } else {
            node = document.createElement("a");
            node.textContent = parts[1];
            node.href = parts[2];
            node.target = "_blank";
            node.rel = "noopener noreferrer";
          }
        } else {
          node = document.createTextNode(token);
        }
      }
      parent.appendChild(node);
      cursor = match.index + token.length;
    }
    if (cursor < text.length) {
      parent.appendChild(document.createTextNode(text.slice(cursor)));
    }
  };

  const appendCode = (parent, language, source) => {
    const frame = document.createElement("div");
    frame.className = "markdown__code";
    const normalizedLanguage = normalizeLanguage(language);
    const toolbar = document.createElement("div");
    toolbar.className = "markdown__code-toolbar";
    const languageLabel = document.createElement("span");
    languageLabel.className = "markdown__language";
    languageLabel.textContent = normalizedLanguage || "Code";
    const pre = document.createElement("pre");
    const code = document.createElement("code");
    if (/^[a-z0-9_+-]{1,24}$/i.test(normalizedLanguage)) {
      code.className = `language-${normalizedLanguage}`;
    }
    code.appendChild(highlightCode(source, normalizedLanguage));
    pre.appendChild(code);

    const copyButton = document.createElement("button");
    copyButton.type = "button";
    copyButton.className = "markdown__copy";
    copyButton.textContent = "Copy code";
    copyButton.setAttribute("aria-label", "Copy code block");
    copyButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(source);
        copyButton.textContent = "Copied";
        window.setTimeout(() => { copyButton.textContent = "Copy code"; }, 1200);
      } catch {
        copyButton.textContent = "Copy unavailable";
      }
    });
    toolbar.append(languageLabel, copyButton);
    frame.append(toolbar, pre);
    parent.appendChild(frame);
  };

  const render = (container, source, options = {}) => {
    const lines = String(source || "").replace(/\r\n?/g, "\n").split("\n");
    container.replaceChildren();
    container.classList.add("is-markdown");

    for (let index = 0; index < lines.length;) {
      const line = lines[index];
      if (!line.trim()) {
        index += 1;
        continue;
      }

      const fence = line.match(/^```\s*([\w.+-]*)\s*$/);
      if (fence) {
        const openingFence = line;
        const codeLines = [];
        let closed = false;
        index += 1;
        while (index < lines.length && !/^```\s*$/.test(lines[index])) {
          codeLines.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) {
          closed = true;
          index += 1;
        }
        if (!closed && !codeLines.length) {
          const paragraph = document.createElement("p");
          appendInline(paragraph, openingFence, options);
          container.appendChild(paragraph);
          continue;
        }
        appendCode(container, fence[1], codeLines.join("\n"));
        continue;
      }

      const heading = line.match(/^(#{1,6})\s+(.+)$/);
      if (heading) {
        const element = document.createElement(`h${heading[1].length}`);
        appendInline(element, heading[2], options);
        container.appendChild(element);
        index += 1;
        continue;
      }

      const alignment = line.match(/^:::(left|center|right)$/);
      if (alignment) {
        const aligned = document.createElement("div");
        aligned.style.textAlign = alignment[1];
        index += 1;
        while (index < lines.length && lines[index].trim() !== ":::") {
          if (lines[index].trim()) {
            const paragraph = document.createElement("p");
            appendInline(paragraph, lines[index], options);
            aligned.appendChild(paragraph);
          }
          index += 1;
        }
        if (index < lines.length) index += 1;
        container.appendChild(aligned);
        continue;
      }

      if (/^\s*\|.*\|\s*$/.test(line) && index + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[index + 1])) {
        const rows = [];
        while (index < lines.length && /^\s*\|.*\|\s*$/.test(lines[index])) {
          const cells = lines[index].trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
          if (!cells.every((cell) => /^:?-{3,}:?$/.test(cell))) rows.push(cells);
          index += 1;
        }
        if (rows.length) {
          const table = document.createElement("table");
          rows.forEach((row, rowIndex) => {
            const tr = document.createElement("tr");
            row.forEach((cell) => {
              const td = document.createElement(rowIndex === 0 ? "th" : "td");
              appendInline(td, cell, options);
              tr.appendChild(td);
            });
            table.appendChild(tr);
          });
          container.appendChild(table);
        }
        continue;
      }

      if (/^(---+|___+|\*\*\*+)$/.test(line.trim())) {
        container.appendChild(document.createElement("hr"));
        index += 1;
        continue;
      }

      if (/^>\s?/.test(line)) {
        const quote = document.createElement("blockquote");
        while (index < lines.length && /^>\s?/.test(lines[index])) {
          const paragraph = document.createElement("p");
          appendInline(paragraph, lines[index].replace(/^>\s?/, ""), options);
          quote.appendChild(paragraph);
          index += 1;
        }
        container.appendChild(quote);
        continue;
      }

      const listItem = line.match(/^\s*([-*+]|\d+\.)\s+(.+)$/);
      if (listItem) {
        const ordered = /\d+\./.test(listItem[1]);
        const list = document.createElement(ordered ? "ol" : "ul");
        while (index < lines.length) {
          const item = lines[index].match(/^\s*([-*+]|\d+\.)\s+(.+)$/);
          if (!item || /\d+\./.test(item[1]) !== ordered) break;
          const element = document.createElement("li");
          appendInline(element, item[2], options);
          list.appendChild(element);
          index += 1;
        }
        container.appendChild(list);
        continue;
      }

      const paragraph = document.createElement("p");
      const paragraphLines = [line];
      index += 1;
      while (index < lines.length && lines[index].trim() && !blockPattern.test(lines[index])) {
        paragraphLines.push(lines[index]);
        index += 1;
      }
      appendInline(paragraph, paragraphLines.join(" "), options);
      container.appendChild(paragraph);
    }
  };

  window.UltronMarkdown = { render };
})();
