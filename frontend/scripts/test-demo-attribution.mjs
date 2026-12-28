import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const code=fs.readFileSync('frontend/public/js/syroce-demo-attribution.js','utf8');
const {getLeadAttribution,getProductPricingHref}=await import('../src/lib/marketingAnalytics.js');
const base='https://pms.syroce.com';
function location(url) { globalThis.window={location:new URL(url,base)}; }
function forward(url,pricing=false) {
  const attr={};
  vm.runInNewContext(code,{URLSearchParams,window:{location:new URL(url,base)},document:{querySelectorAll:s=>s.includes('fiyatlar')===pricing?[{setAttribute:(k,v)=>attr[k]=v}]:[]}});
  return attr.href;
}
const guide='/otel-programi/tesis-turleri/butik-otel-programi/';
const utm={utm_source:'google',utm_medium:'cpc',utm_campaign:'smoke'};
const query=new URLSearchParams({...utm, unrelated:'discard'}).toString();
for(const first of ['/otel-programi',guide]){
  location(first+'?'+query);
  const prices=first==='/otel-programi'?getProductPricingHref():forward(first+'?'+query,true);
  assert.equal(new URL(prices,base).pathname,'/otel-programi/fiyatlar/');
  location(forward(prices));
  assert.equal(window.location.hash,'#demo');
  assert.equal(window.location.search.includes('unrelated'),false);
  assert.deepEqual(getLeadAttribution(),{...utm,landing_path:first});
}
location('/otel-programi');
assert.equal(getProductPricingHref(),'/otel-programi/fiyatlar/');
location('/otel-programi?'+query+'#demo');
assert.deepEqual(getLeadAttribution(),{...utm,landing_path:'/otel-programi'});
for(const bad of ['https://example.com','/otel-programix','/otel-programi//','/otel-programi/../auth']){
  location(forward('/otel-programi/fiyatlar/?landing_path='+encodeURIComponent(bad)));
  assert.deepEqual(getLeadAttribution(),{landing_path:'/otel-programi/fiyatlar/'});
}
assert.match(fs.readFileSync('frontend/src/pages/HotelPmsLandingPage.jsx','utf8'),/ref=\{pricingLink\} href="\/otel-programi\/fiyatlar\/"/);
console.log('Passed hub, guide, direct, untagged and rejected-path cases.');
