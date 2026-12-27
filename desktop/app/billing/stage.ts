/**
 * Moves the parts of the billing screen, like objects with weight instead of by fixed times.
 *
 * Every movement is a "spring": a value is pulled to its goal and braked. It can get a new goal at any moment and goes on smoothly, so
 * nobody ever waits for an animation. Two numbers of the design describe it: stiffness 320 (how strongly it pulls), damping 30 (how much it
 * brakes).
 *
 *     reel    which medicine is in the middle (1.5 = between the second and the third)
 *     open    0 = empty screen, 1 = there is a bill
 *     ask     1 = a question or the prescription is in front
 *     money   1 = the details of the bill are open, so the total stays visible
 *     pay     1 = the total is in the middle
 *
 * React draws the texts; this file only sets "transform" and "opacity", which is cheap even on an old PC.
 */

import { clamp } from "../logic/words.ts";
import type { Desk } from "./desk.ts";

const STIFFNESS = 320;
const DAMPING = 30;
/** Calculated in small steps, otherwise a slow frame would make the spring jump. */
const STEPS_PER_FRAME = 4;
const LONGEST_FRAME = 40;
/** Space between the big line and its neighbours, and between the others, in pixels. */
const ABOVE = 96;
const BELOW = 160;
const ROW = 60;
const SMALL = 0.42;
/** Dragging by this many pixels moves the list by one medicine. */
const DRAG_PER_ROW = 105;
/** A row that is pulled to the left further than this is removed. */
const REMOVE_DISTANCE = 200;
const MAIN_BUTTON_SPACE = 184;

type Spring = { value: number; speed: number; goal: number };
type Slide = Spring & { side: Spring; isNew: boolean; isHeld: boolean };

function spring(value: number): Spring {
  return { value, speed: 0, goal: value };
}

function between(from: number, to: number, part: number): number {
  return from + (to - from) * part;
}

/** Moves a spring on by some seconds. Returns false when it has arrived. */
export function moveSpring(own: Spring, seconds: number, tiny: number): boolean {
  for (let step = 0; step < STEPS_PER_FRAME; step += 1) {
    own.speed += ((own.goal - own.value) * STIFFNESS - own.speed * DAMPING) * (seconds / STEPS_PER_FRAME);
    own.value += own.speed * (seconds / STEPS_PER_FRAME);
  }
  if (Math.abs(own.goal - own.value) < tiny && Math.abs(own.speed) < tiny * 12) {
    own.value = own.goal;
    own.speed = 0;
    return false;
  }
  return true;
}

function put(element: HTMLElement, x: number, y: number, scale: number, visible: number): void {
  element.style.transform = `translate3d(${x}px,${y}px,0) scale(${scale})`;
  element.style.opacity = String(clamp(visible, 0, 1));
  element.style.visibility = visible > 0.02 ? "visible" : "hidden";
}

export class Stage {
  private readonly root: HTMLElement;
  private readonly desk: Desk;
  private readonly springs = { reel: spring(0), open: spring(0), ask: spring(0), money: spring(0), pay: spring(0) };
  /** Extra movement of single rows: arriving, closing a gap, being pulled aside. */
  private readonly slides = new Map<string, Slide>();
  private keys: string[] = [];
  private customer = -1;
  private frame = 0;
  private lastTime = 0;
  private isDragging = false;
  private stopDrag: (() => void) | null = null;
  private wheel = 0;
  /** True shortly after dragging, so that letting go is not taken for a click. */
  hasMoved = false;

  constructor(root: HTMLElement, desk: Desk) {
    this.root = root;
    this.desk = desk;
  }

  /** Listens to window size, wheel and fonts. Returns the function that stops it. */
  start(): () => void {
    const resize = (): void => this.place();
    const wheel = (event: WheelEvent): void => this.turn(event);
    window.addEventListener("resize", resize);
    this.root.addEventListener("wheel", wheel, { passive: false });
    void document.fonts.ready.then(resize);
    return () => {
      window.removeEventListener("resize", resize);
      this.root.removeEventListener("wheel", wheel);
      cancelAnimationFrame(this.frame);
      this.stopDrag?.();
    };
  }

  private part(name: string): HTMLElement {
    return this.root.querySelector(`[data-part="${name}"]`) as HTMLElement;
  }

  private slide(key: string): Slide {
    let own = this.slides.get(key);
    if (own === undefined) {
      own = { ...spring(0), side: spring(0), isNew: false, isHeld: false };
      this.slides.set(key, own);
    }
    return own;
  }

  /** Called after every drawing: gives the springs new goals and starts them. */
  update(): void {
    const { desk, springs } = this;
    const keys = desk.rows().map(({ key }) => key);
    this.noticeChanges(keys);
    const { mode } = desk;
    springs.open.goal = keys.length > 0 || mode !== "bill" ? 1 : 0;
    springs.ask.goal = mode === "bill" || mode === "pay" || mode === "done" ? 0 : 1;
    springs.money.goal = mode === "details" ? 1 : 0;
    springs.pay.goal = mode === "pay" || mode === "done" ? 1 : 0;
    if (!this.isDragging) {
      springs.reel.goal = desk.focus;
    }
    this.place();
    this.run();
  }

  /** Compares the rows with those of the last drawing: new ones glide in from below, and the others close the gap of a removed one. */
  private noticeChanges(keys: string[]): void {
    const isOtherCustomer = this.customer !== this.desk.customer.id;
    if (isOtherCustomer) {
      this.slides.clear();
      this.springs.reel.value = this.desk.focus;
    }
    let isAfterGap = false;
    this.keys.forEach((key, index) => {
      if (isOtherCustomer) {
        return;
      }
      if (!keys.includes(key)) {
        isAfterGap = true;
        this.slides.delete(key);
        if (this.springs.reel.value > index) {
          this.springs.reel.value -= 1;
        }
      } else if (isAfterGap) {
        this.slide(key).value += 1;
      }
    });
    keys
      .filter((key) => isOtherCustomer || !this.keys.includes(key))
      .forEach((key, index) => {
        const own = this.slide(key);
        own.value = isOtherCustomer ? 0.5 + index * 0.12 : 1.4 + index * 0.5;
        own.isNew = true;
      });
    this.keys = keys;
    this.customer = this.desk.customer.id;
  }

  private run(): void {
    if (this.frame === 0) {
      this.lastTime = 0;
      this.frame = requestAnimationFrame((time) => this.tick(time));
    }
  }

  private tick(time: number): void {
    const seconds = Math.min(this.lastTime === 0 ? 16 : time - this.lastTime, LONGEST_FRAME) / 1000;
    this.lastTime = time;
    const isCalm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const move = (own: Spring, tiny: number): boolean => {
      if (isCalm) {
        own.value = own.goal;
        own.speed = 0;
        return false;
      }
      return moveSpring(own, seconds, tiny);
    };
    let isMoving = false;
    for (const own of Object.values(this.springs)) {
      if (!(this.isDragging && own === this.springs.reel) && move(own, 0.0008)) {
        isMoving = true;
      }
    }
    for (const [key, own] of this.slides) {
      if (own.isHeld) {
        continue;
      }
      const isGliding = move(own, 0.001);
      const isSliding = move(own.side, 0.4);
      if (isGliding || isSliding) {
        isMoving = true;
      } else {
        this.slides.delete(key);
      }
    }
    this.place();
    this.frame = isMoving ? requestAnimationFrame((next) => this.tick(next)) : 0;
  }

  /** Puts every part where it belongs at this instant. */
  place(): void {
    const width = this.root.clientWidth;
    const height = this.root.clientHeight;
    const margin = Math.max(32, (width - 1120) / 2);
    const inner = width - 2 * margin;
    const base = height - 66;
    const middle = height * 0.41;
    const { ask, open, money, pay } = this.springs;
    const busy = clamp(ask.value + pay.value, 0, 1);

    this.placeRows({ width, margin, inner, middle, base, busy });

    const total = this.part("total");
    const totalWidth = total.offsetWidth;
    const big = Math.min(1, inner / totalWidth);
    const small = 0.4;
    const payLine = height * 0.42;
    const x = between(width - margin - MAIN_BUTTON_SPACE - totalWidth * small, (width - totalWidth * big) / 2, pay.value);
    const y = between(base - 85 * small, payLine - 85 * big, pay.value);
    put(total, x, y, between(small, big, pay.value), open.value * (1 - ask.value + money.value));
    put(this.part("for"), 0, between(payLine - 90, payLine - 142, pay.value), 1, pay.value * 1.5 - 0.5);
    put(this.part("ways"), 0, between(payLine + 160, payLine + 112, pay.value), 1, pay.value * 1.5 - 0.5);

    const question = this.part("ask");
    question.style.width = `${inner}px`;
    // Long questions begin higher, so that the last answer stays above the typing line.
    const top = clamp(base - 60 - question.offsetHeight, 74, Math.max(98, middle - 190));
    put(question, margin, between(middle, top, ask.value), 1, ask.value * 1.5 - 0.5);

    const line = this.part("line");
    line.style.width = `${inner}px`;
    const { mode } = this.desk;
    const canType = mode === "rx" || mode === "details" || mode === "bill";
    put(line, margin, between(middle, base, open.value), between(1, 0.44, open.value), 1 - (canType ? pay.value : busy) * 1.6);
    line.style.visibility = "visible"; // It stays see-through, but goes on receiving the keys.
    const read = this.part("read");
    read.style.maxWidth = `${inner}px`;
    put(read, margin + 2, between(middle + 58, base - 62, open.value), 1, 1 - pay.value * 2);
    const next = this.part("next");
    next.style.right = `${margin}px`;
    put(next, 0, base - 30, 1, this.desk.typed.trim() !== "" || open.value > 0.3 ? 1 : 0);
  }

  private placeRows(room: { width: number; margin: number; inner: number; middle: number; base: number; busy: number }): void {
    const { width, margin, inner, middle, base, busy } = room;
    const { reel, pay } = this.springs;
    const roomAbove = (middle - 122) / ROW;
    const roomBelow = (base - 78 - middle - 100) / ROW;
    this.root.querySelectorAll<HTMLElement>("[data-row]").forEach((element, index) => {
      const own = this.slides.get(element.dataset["row"] ?? "");
      const offset = index + (own?.value ?? 0) - reel.value;
      const away = Math.abs(offset);
      const near = Math.min(away, 1);
      const rest = Math.max(away - 1, 0);
      const y = offset < 0 ? -(near * ABOVE + rest * ROW) : near * BELOW + rest * ROW;
      const side = own?.side.value ?? 0;
      let visible = between(1, 0.7, near) * clamp(((offset < 0 ? roomAbove : roomBelow) - away) * 2.5, 0, 1);
      visible *= own?.isNew === true ? clamp(1 - Math.abs(own.value) / 2, 0, 1) : 1;
      visible *= (1 - busy * 1.4) * clamp(1 + side / (width * 0.5), 0, 1);
      element.style.left = element.style.right = `${margin}px`;
      put(element, side, middle + y * (1 - pay.value * 0.6), 1, visible);
      const [left, right, more] = ["left", "right", "more"].map((name) => element.querySelector(`.${name}`)) as [HTMLElement, HTMLElement, HTMLElement];
      // A name that does not fit beside its price gets smaller letters and a second line.
      if (!element.classList.contains("long") && left.offsetWidth + right.offsetWidth + 24 > inner) {
        element.classList.add("long");
      }
      const scale = `scale(${between(1, SMALL, near) * (1 - pay.value * 0.3)})`;
      left.style.transform = scale;
      right.style.transform = scale;
      const isOpen = clamp(1 - away * 2.4, 0, 1);
      more.style.opacity = String(isOpen);
      more.style.visibility = isOpen > 0.02 && visible > 0.02 ? "visible" : "hidden";
    });
  }

  // ---------- mouse, touch, wheel ----------

  private turn(event: WheelEvent): void {
    if (this.desk.mode !== "bill") {
      return;
    }
    event.preventDefault();
    this.wheel += event.deltaMode === 0 ? event.deltaY : event.deltaY * 30;
    if (Math.abs(this.wheel) > 50) {
      this.desk.focusOn(this.desk.focus + Math.sign(this.wheel));
      this.wheel = 0;
    }
  }

  /** Up and down turns the list. To the left takes one medicine off the bill. */
  drag(event: PointerEvent): void {
    if (event.button !== 0 || this.desk.mode !== "bill") {
      return;
    }
    this.stopDrag?.();
    const row = (event.target as HTMLElement).closest<HTMLElement>("[data-row]");
    const key = row?.dataset["row"] ?? null;
    const start = { x: event.clientX, y: event.clientY, reel: this.springs.reel.value };
    const end = this.keys.length - 1;
    let direction: "side" | "reel" | null = null;
    let last = { place: 0, time: performance.now() };
    let speed = 0;
    let moved = 0;
    const move = (now: PointerEvent): void => {
      const [dx, dy] = [now.clientX - start.x, now.clientY - start.y];
      moved = dx;
      if (direction === null) {
        if (Math.max(Math.abs(dx), Math.abs(dy)) < 7) {
          return;
        }
        direction = Math.abs(dx) > Math.abs(dy) && key !== null ? "side" : "reel";
        this.hasMoved = true;
        this.root.setPointerCapture(now.pointerId);
        this.isDragging = direction === "reel";
        last = { place: direction === "reel" ? now.clientY : now.clientX, time: performance.now() };
        if (direction === "side") {
          this.slide(key as string).isHeld = true;
        }
      }
      const place = direction === "reel" ? now.clientY : now.clientX;
      const time = performance.now();
      if (time > last.time) {
        speed = speed * 0.4 + ((place - last.place) / (time - last.time)) * 600;
        last = { place, time };
      }
      if (direction === "reel") {
        // Beyond the ends the list follows only a little, like a rubber band.
        const wanted = start.reel - dy / DRAG_PER_ROW;
        this.springs.reel.value = wanted < 0 ? wanted * 0.3 : wanted > end ? end + (wanted - end) * 0.3 : wanted;
      } else {
        this.slide(key as string).side.value = dx > 0 ? dx * 0.15 : dx;
      }
      this.place();
    };
    const up = (): void => {
      this.stopDrag?.();
      if (direction === null) {
        return;
      }
      if (performance.now() - last.time > 90) {
        speed = 0; // The finger rested before it was lifted.
      }
      if (direction === "reel") {
        this.isDragging = false;
        this.springs.reel.speed = -speed / DRAG_PER_ROW;
        this.desk.focusOn(Math.round(this.springs.reel.value + this.springs.reel.speed * 0.16));
      } else {
        const own = this.slide(key as string);
        own.isHeld = false;
        own.side.speed = speed;
        if (moved + speed * 0.12 < -REMOVE_DISTANCE) {
          void this.desk.remove(this.keys.indexOf(key as string));
        } else {
          this.run();
        }
      }
      setTimeout(() => {
        this.hasMoved = false;
      }, 0);
    };
    this.stopDrag = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      this.stopDrag = null;
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  }
}
