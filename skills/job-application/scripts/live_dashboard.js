const { spawn } = require('node:child_process');
const path = require('node:path');
const { createInterface } = require('node:readline');

const WIDTH = 720;
const HEIGHT = 460;
const STOP_CODE = 'JAS_LIVE_STOP';

class ApplicationLiveView {
  constructor(steps) {
    this.steps = steps;
    this.current = 0;
    this.paused = false;
    this.stopped = false;
    this.ended = false;
    this.child = spawn(process.env.JAS_LIVE_PYTHON || 'python',
      [path.join(__dirname, 'live_dashboard.py')], {
        stdio: ['pipe', 'pipe', 'inherit'],
        windowsHide: true,
      });
    this.child.stdin.on('error', () => this.disconnect());
    this.commands = createInterface({ input: this.child.stdout });
    this.commands.on('line', line => {
      if (line === '"pause"') this.paused = true;
      if (line === '"resume"') {
        this.paused = false;
        this.release?.();
      }
      if (line === '"stop"') this.disconnect();
    });
    this.child.on('exit', () => this.disconnect());
  }

  static async open(steps, browser, page) {
    const live = new ApplicationLiveView(steps);
    try {
      await live.waitUntilReady();
      live.send('workflow', '', steps.map(label => ({ label })));
      await live.watch(browser, page);
      return live;
    } catch (error) {
      live.finish('error');
      live.child.kill();
      throw error;
    }
  }

  waitUntilReady() {
    return new Promise((resolve, reject) => {
      const finish = error => {
        clearTimeout(timer);
        this.child.off('error', failed);
        this.child.off('exit', failed);
        this.commands.off('line', ready);
        if (error) reject(error);
        else resolve();
      };
      const ready = line => {
        if (line === '"ready"') finish();
      };
      const failed = () => finish(new Error(
        'Could not open Live View. Install the browser skill Python requirements and Tkinter, or set JAS_LIVE_PYTHON.'));
      const timer = setTimeout(failed, 10000);
      this.child.once('error', failed);
      this.child.once('exit', failed);
      this.commands.on('line', ready);
    });
  }

  disconnect() {
    if (!this.ended) this.stopped = true;
    this.paused = false;
    this.release?.();
  }

  send(...message) {
    if (this.child.stdin.writable && !this.child.stdin.destroyed) {
      this.child.stdin.write(JSON.stringify(message) + '\n');
    }
  }

  async watch(browser, page) {
    try {
      const cdp = await browser.newCDPSession(page);
      cdp.on('Page.screencastFrame', frame => {
        cdp.send('Page.screencastFrameAck', { sessionId: frame.sessionId }).catch(() => {});
        if (!this.ended && !this.child.stdin.writableNeedDrain) this.send('frame', frame.data);
      });
      await cdp.send('Page.startScreencast', {
        format: 'png', maxWidth: WIDTH, maxHeight: HEIGHT,
      });
      this.cdp = cdp;
    } catch {
      this.send('preview_unavailable');
    }
  }

  checkStop() {
    if (this.stopped) {
      const error = new Error('Application stopped from Live View.');
      error.code = STOP_CODE;
      throw error;
    }
  }

  async stage(index, page, { canPause = true } = {}) {
    if (this.current) {
      this.send('step', this.current, 'Done');
      this.current = 0;
    }
    this.checkStop();
    if (canPause && this.paused) {
      const startUrl = new URL(page.url());
      this.send('paused', index);
      let closed;
      await new Promise(resolve => {
        this.release = resolve;
        closed = resolve;
        page.once('close', closed);
      });
      page.off('close', closed);
      this.release = null;
      this.checkStop();
      if (page.isClosed()) throw new Error('The application tab closed during the pause.');
      const resumedUrl = new URL(page.url());
      if (startUrl.origin !== resumedUrl.origin || startUrl.pathname !== resumedUrl.pathname ||
          startUrl.search !== resumedUrl.search) {
        throw new Error('The application page changed during the pause. Reopen the original job before running again.');
      }
      this.send('resumed');
    } else if (!canPause) {
      this.paused = false;
      this.send('finishing_checks', this.steps[index - 1]);
    }
    this.current = index;
    this.send('step', index, 'Running');
  }

  async captureFinal() {
    if (!this.cdp || this.child.stdin.destroyed) return;
    try {
      const { cssLayoutViewport: view } = await this.cdp.send('Page.getLayoutMetrics');
      const { pageX: x, pageY: y, clientWidth: width, clientHeight: height } = view;
      if (width > 0 && height > 0) {
        const frame = await this.cdp.send('Page.captureScreenshot', {
          format: 'png',
          clip: { x, y, width, height, scale: Math.min(1, WIDTH / width, HEIGHT / height) },
        });
        this.send('frame', frame.data);
      }
    } catch {
      // Keep the last streamed frame.
    }
  }

  finish(outcome) {
    if (this.ended) return;
    this.ended = true;
    if (this.current) this.send('step', this.current, {
      success: 'Done', stopped: 'Stopped', error: 'Needs attention',
    }[outcome]);
    const results = {
      success: [0, 'Run complete', 'Review the application result and evidence in your terminal.'],
      stopped: [130, 'Run stopped', 'The runner stopped at a step boundary.'],
      error: [1, 'Run needs attention', 'Review the blocker and evidence in your terminal.'],
    };
    this.send('finished', ...results[outcome]);
    this.child.stdin.end();
    this.commands.close();
    this.child.stdout.destroy();
    this.child.unref();
  }
}

module.exports = { ApplicationLiveView, STOP_CODE };
