const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');
const reply = (data, status = 200) => ({status, ok: status < 400, json: async () => data});
const history = (seconds) => ({resolution: 'samples', points: [], start: 1, end: seconds + 1});

function dashboard() {
    const elements = new Map();
    const element = (id) => {
        if (!elements.has(id)) {
            elements.set(id, {value: '', addEventListener() {}, querySelector: () => ({disabled: false})});
        }
        return elements.get(id);
    };
    const context = vm.createContext({
        document: {getElementById: element, querySelectorAll: () => [], addEventListener() {}},
        window: {addEventListener() {}}, setInterval() {}, AbortSignal, performance,
        fetch: () => new Promise(() => {}),
    });
    const run = (code) => vm.runInContext(code, context);
    run(script);
    return {context, element, run};
}

test('unconfigured Linux login points to the Bash setup script', async () => {
    const {context, element, run} = dashboard();
    context.fetch = async () => reply({authenticated: false, configured: false});
    await run('loadSession()');
    assert.match(element('login-message').textContent, /bash \.\/setup\.sh/);
});

test('expired session acquires a fresh anonymous CSRF token', async () => {
    const {context, run} = dashboard();
    run("authenticated=true; csrf='expired'");
    context.fetch = async (url) => url === '/api/session'
        ? reply({authenticated: false, configured: true, csrf: 'replacement'})
        : reply({detail: 'Sign in'}, 401);
    await assert.rejects(run("api('/api/live')"), /Sign in/);
    await new Promise(setImmediate);
    assert.equal(run('csrf'), 'replacement');
    assert.equal(run('authenticated'), false);
});

test('history range changed during a slow request loads the latest range', async () => {
    const {context, element, run} = dashboard();
    run('authenticated=true');
    element('history-range').value = '300';
    let release;
    const requests = [];
    context.fetch = (url) => {
        requests.push(url);
        if (requests.length === 1) return new Promise((resolve) => { release = resolve; });
        return Promise.resolve(reply(history(Number(url.split('=')[1]))));
    };
    const first = run('loadHistory()');
    element('history-range').value = '3600';
    await run('loadHistory()');
    release(reply(history(300)));
    await first;
    await new Promise(setImmediate);
    assert.deepEqual(requests, ['/api/history?seconds=300', '/api/history?seconds=3600', '/api/history?seconds=300']);
    assert.equal(run('historyData.end'), 3601);
    assert.equal(run('overviewData.end'), 301);
});

test('slow events response cannot overwrite a newer filter', async () => {
    const {context, element, run} = dashboard();
    run('authenticated=true');
    let release;
    context.fetch = (url) => url.includes('kind=linux')
        ? new Promise((resolve) => { release = resolve; })
        : Promise.resolve(reply({events: []}));
    element('event-filter').value = 'linux';
    const old = run('loadEvents()');
    element('event-filter').value = 'alert';
    await run('loadEvents()');
    release(reply({events: [{ts: 1, id: 1, component: 'Old filter', kind: 'linux'}]}));
    await old;
    assert.match(element('events-content').innerHTML, /No hardware warnings/);
});

test('chart clears hover and keeps values and partial summary buckets inside plot', () => {
    const {context, run} = dashboard();
    const coordinates = [];
    const plot = new Proxy({}, {
        get: (_, key) => key === 'moveTo' ? (x, y) => coordinates.push([x, y]) : () => {},
    });
    context.canvas = {clientWidth: 400, clientHeight: 180, dataset: {chartGroup: 'history'},
        getContext: () => plot, nextElementSibling: {}};
    context.data = {start: 100, end: 300, points: [
        {ts: 80, values: {'cpu.temperature': 115}, max: {'cpu.temperature': 120}, min: {'cpu.temperature': -10}},
    ]};
    run("drawChart(canvas, chartSpecs.find(s=>s[0]==='cpu.temperature'),data)");
    assert.ok(coordinates.every(([x, y]) => x >= 36 && y >= 18));
    assert.equal(typeof context.canvas.onpointermove, 'function');
    run("drawChart(canvas, chartSpecs.find(s=>s[0]==='cpu.temperature'),null)");
    assert.equal(context.canvas.onpointermove, null);
    assert.match(context.canvas.nextElementSibling.textContent, /N\/A/);
});
