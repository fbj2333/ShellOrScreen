function element(node, attrs, children) {
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children.flat(Infinity));
  return node;
}
export const h = (tag, attrs = {}, ...children) => element(document.createElement(tag), attrs, children);
export const svg = (tag, attrs = {}, ...children) =>
  element(document.createElementNS('http://www.w3.org/2000/svg', tag), attrs, children);
