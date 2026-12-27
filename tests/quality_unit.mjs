// Unit tests for the mobile render quality policy (web/src/world/quality.js).
// Run: node tests/quality_unit.mjs
import { QUALITY, DprController, detectQuality, shortestAngle } from '../web/src/world/quality.js';

let failed = 0;
const near = (a, b, eps = 1e-9) => Math.abs(a - b) < eps;
function check(name, cond, detail = '') {
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ' — ' + detail : ''}`);
  if (!cond) failed += 1;
}

// ---- detectQuality ---------------------------------------------------------
{
  const d = detectQuality({ devicePixelRatio: 3 });
  check('desktop: DPR capped at 2, no draw-distance cap, DRS off',
    d.mobile === false && d.baseDpr === 2 && d.drawDistance === 0 && d.drsEnabled === false,
    JSON.stringify(d));
}
{
  const d = detectQuality({ coarsePointer: true, devicePixelRatio: 3, deviceMemory: 8, hardwareConcurrency: 8 });
  check('mobile: DPR capped at 1.5, draw distance 96m, DRS on',
    d.mobile === true && d.lowEnd === false && d.baseDpr === 1.5 && d.drawDistance === 96 && d.drsEnabled === true &&
    d.shadowMap === 1024,
    JSON.stringify(d));
}
{
  const d = detectQuality({ touch: true, devicePixelRatio: 3, deviceMemory: 4, hardwareConcurrency: 8 });
  check('low-end mobile (4GB): DPR 1.25, draw distance 64m, lowEnd=true',
    d.mobile === true && d.lowEnd === true && d.baseDpr === 1.25 && d.drawDistance === 64,
    JSON.stringify(d));
}
{
  const d = detectQuality({ coarsePointer: true, devicePixelRatio: 1, deviceMemory: 8, hardwareConcurrency: 4 });
  check('low-end by core count (4 cores): 1.25 DPR / 64m',
    d.lowEnd === true && d.baseDpr === 1 && d.drawDistance === 64, JSON.stringify(d));
}
{
  const d = detectQuality({ coarsePointer: true, devicePixelRatio: 2.625, deviceMemory: 8, hardwareConcurrency: 8 });
  check('mobile DPR never exceeds MAX_MOBILE_DPR (2.625 -> 1.5)', d.baseDpr === 1.5, String(d.baseDpr));
}

// ---- DprController ---------------------------------------------------------
{
  const ctrl = new DprController({ baseDpr: 1.5 });
  check('DRS idle stays at base DPR', ctrl.update(0, 0) === 1.5 && ctrl.degraded === false);
  check('DRS triggers at >= 0.8 rad/s → base * 0.65 = 0.975',
    Math.abs(ctrl.update(16, 0.8) - 0.975) < 1e-9 && ctrl.degraded === true,
    String(ctrl.update(16, 0.8)));
  check('DRS stays engaged right after stopping', near(ctrl.update(100, 0), 0.975));
  check('DRS does not restore before 500ms calm', near(ctrl.update(599, 0), 0.975) && ctrl.degraded === true);
  check('DRS restores to base after 500ms calm', ctrl.update(601, 0) === 1.5 && ctrl.degraded === false);
}
{
  // hysteresis: slow drift inside the "moving but below threshold" band restarts the timer
  const ctrl = new DprController({ baseDpr: 1.5 });
  ctrl.update(0, 2.0); // degraded
  ctrl.update(100, 0.2); // calm band → timer starts at 100
  ctrl.update(450, 0.6); // above calm band (0.8*0.5=0.4) → timer resets
  check('DRS hysteresis: mid-band motion restarts the calm timer', near(ctrl.update(500, 0.2), 0.975) && ctrl.degraded === true);
  check('DRS hysteresis: timer restarted at 500, restores at 1001', ctrl.update(1001, 0.2) === 1.5 && ctrl.degraded === false);
}
{
  const ctrl = new DprController({ baseDpr: 2 });
  check('DRS uses configured scale (base 2 * 0.65 = 1.3)', Math.abs(ctrl.update(0, 3) - 1.3) < 1e-9);
}
{
  const ctrl = new DprController({ baseDpr: 1.5 });
  check('DRS tolerates NaN velocity without degrading', ctrl.update(0, NaN) === 1.5 && ctrl.degraded === false);
}
check('shortestAngle wraps ±π correctly',
  Math.abs(shortestAngle(Math.PI * 1.9) - (-Math.PI * 0.1)) < 1e-9 && Math.abs(shortestAngle(-Math.PI * 1.9) - Math.PI * 0.1) < 1e-9);
check('QUALITY constants match the documented spec',
  QUALITY.MAX_MOBILE_DPR === 1.5 && QUALITY.LOW_END_MOBILE_DPR === 1.25 && QUALITY.DRS_MIN_SCALE === 0.65 &&
  QUALITY.DRS_ANGULAR_VEL_RAD === 0.8 && QUALITY.DRS_RECOVER_DELAY_MS === 500 &&
  QUALITY.MOBILE_DRAW_DIST_M === 96 && QUALITY.LOW_END_DRAW_DIST_M === 64);

console.log(failed === 0 ? '\nRESULT: PASS' : `\nRESULT: FAIL (${failed})`);
process.exit(failed === 0 ? 0 : 1);