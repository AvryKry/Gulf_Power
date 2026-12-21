// usage: node pdf.js <cheatsheet .html> [output .pdf]   (needs: npm install playwright)
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto('file://' + require('path').resolve(process.argv[2] || 'dss_toolkit_Cheatsheet.html')); await p.evaluate(() => document.fonts.ready);
  await p.pdf({ path: require('path').resolve(process.argv[3] || 'dss_toolkit_Cheatsheet.pdf'), format: 'Letter', displayHeaderFooter: true,
    headerTemplate: '<div style="font-size:7px;color:#888;width:100%;padding-left:0.45in;font-family:Inter">dss_toolkit Cheatsheet</div>',
    footerTemplate: '<div style="font-size:7px;color:#888;width:100%;text-align:right;padding-right:0.45in;font-family:Inter">Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>',
    margin: { top: '0.75in', bottom: '0.8in', left: '0.75in', right: '0.75in' } });
  await b.close();
})();
