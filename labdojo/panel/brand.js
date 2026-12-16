// Keep brand names selectable and searchable, including in translated labels.
function wordmark() {
  const name = document.createElement('span');
  const dojo = document.createElement('span');
  name.className = 'brand-name';
  dojo.textContent = 'Dojo';
  name.append('Lab', dojo);
  return name;
}

function brandedText(text) {
  const fragment = document.createDocumentFragment();
  const parts = text.split(/(?<![\w./@-])LabDojo(?![\w/@-])/);
  parts.forEach((part, index) => {
    if (index) fragment.append(wordmark());
    fragment.append(part);
  });
  return fragment;
}

export function setBrandText(element, text) {
  if (!text?.includes('LabDojo')) {
    element.textContent = text;
    return;
  }
  // Keep the complete label together even when the parent uses flex layout.
  const label = document.createElement('span');
  label.append(brandedText(text));
  element.replaceChildren(label);
}

// Docs are static. Leave code, search controls and literal URLs intact.
const docs = document.querySelector('.md-main');
if (docs) {
  const walker = document.createTreeWalker(docs, NodeFilter.SHOW_TEXT);
  const matches = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.data.includes('LabDojo') && !node.parentElement.closest('pre, code, kbd, samp, script, style, svg, textarea, .brand-name')) {
      matches.push(node);
    }
  }
  for (const node of matches) node.replaceWith(brandedText(node.data));
}
