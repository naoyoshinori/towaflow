# Vendored libraries

The Web UI loads nothing from other sites, so the libraries it uses are kept here as they were published on npm.
Update one by installing the new release from npm and copying the file named below over the old one, then update the version below and run `python tools/vendor_checksums.py` to rewrite `SHA256SUMS`. `tests/unit/test_vendor_integrity.py` checks the files against that list, the versions and licences against this table, and that no file points at a source map.

| File | Package | Version | License | Used for |
|---|---|---|---|---|
| `marked.esm.js` | [marked](https://www.npmjs.com/package/marked) `lib/marked.esm.js` | 18.2.0 | MIT | Markdown to HTML |
| `purify.esm.js` | [dompurify](https://www.npmjs.com/package/dompurify) `dist/purify.es.mjs` | 3.4.17 | MPL-2.0 OR Apache-2.0 | cleans that HTML before it is shown |
| `mermaid.min.js` | [mermaid](https://www.npmjs.com/package/mermaid) `dist/mermaid.min.js` | 12.3.0 | MIT | diagrams in ` ```mermaid ` blocks; loaded only when one is shown |

The source map comment was removed from each file. License texts are in `licenses/`.
