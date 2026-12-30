/**
 * Moves the parts of the first screen: topics on a reel, pages that come up from below, the request that is pushed aside, the button that is held.
 *
 * It only sets transform and opacity. A cheap phone can do both without calculating the page again. React draws the content and never touches these two values.
 *
 * A SPRING pulls a value to its goal, like a weight on a spring: the further away, the stronger. It can be caught at any moment, so a finger never has to wait for the
 * end of a movement. Stiffness 300 and damping 30 are from the owner's design.
 *
 * Read next: Home.tsx and OwnerApp.tsx, which call it.
 */

const STIFFNESS = 300;
const DAMPING = 30;
/** Pixels of finger movement for one topic. */
const DRAG_PER_TOPIC = 200;
const HOLD_SECONDS = 0.95;
/** From this width on, the page of the topic stands beside the reel (look.css uses the same number). */
export const WIDE = 900;

type Spring = { now: number; speed: number; goal: number; isHeld: boolean };
type Name = "reel" | "page" | "sheet" | "card" | "fill";
export type Speed = { x: number; y: number };

const spring = (): Spring => ({ now: 0, speed: 0, goal: 0, isHeld: false });
export const clamp = (value: number, least: number, most: number): number => Math.max(least, Math.min(most, value));
const mix = (from: number, to: number, part: number): number => from + (to - from) * part;

/** One step of a spring. Four small steps instead of one large one, because a slow phone skips pictures and a large step would overshoot. */
export function step(one: Spring, seconds: number): void {
  for (let part = 0; part < 4; part += 1) {
    one.speed += ((one.goal - one.now) * STIFFNESS - one.speed * DAMPING) * (seconds / 4);
    one.now += one.speed * (seconds / 4);
  }
}

/** On which topic the reel stops when the finger leaves it. A quick flick goes on by one, never by two: nobody should skip a topic by accident. */
export function landing(now: number, speed: number, from: number, last: number): number {
  return clamp(clamp(Math.round(now + speed * 0.18), Math.round(from) - 1, Math.round(from) + 1), 0, last);
}

export class Stage {
  root: HTMLElement | null = null;
  /** Called when the button was held long enough. */
  held: () => void = () => undefined;
  /** true directly after a drag, so that lifting the finger does not press the button below it. */
  wasDragged = false;
  private readonly springs: Record<Name, Spring> = { reel: spring(), page: spring(), sheet: spring(), card: spring(), fill: spring() };
  private frame = 0;
  private last = 0;
  private isHolding = false;
  private stopFollowing: (() => void) | null = null;

  private get isCalm(): boolean {
    return matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  get isWide(): boolean {
    return (this.root?.clientWidth ?? 0) >= WIDE;
  }

  close(): void {
    cancelAnimationFrame(this.frame);
    this.stopFollowing?.();
  }

  // ---------- goals ----------

  go(name: Name, goal: number): void {
    this.springs[name].goal = goal;
    this.run();
  }

  /** Puts a part somewhere without a movement. */
  set(name: Name, value: number): void {
    Object.assign(this.springs[name], { now: value, goal: value, speed: 0 });
    this.place();
  }

  private run(): void {
    if (this.frame === 0) {
      this.last = 0;
      this.frame = requestAnimationFrame((time) => this.tick(time));
    }
  }

  private tick(time: number): void {
    const seconds = Math.min(this.last === 0 ? 16 : time - this.last, 40) / 1000;
    this.last = time;
    let isMoving = this.isHolding;
    if (this.isHolding) {
      const { fill } = this.springs;
      fill.now = Math.min(1, fill.now + seconds / HOLD_SECONDS);
      if (fill.now >= 1) {
        this.isHolding = false;
        this.set("fill", 0);
        navigator.vibrate?.(30);
        this.held();
      }
    }
    for (const [name, one] of Object.entries(this.springs)) {
      if (one.isHeld || (name === "fill" && this.isHolding)) {
        continue;
      }
      if (this.isCalm) {
        Object.assign(one, { now: one.goal, speed: 0 });
        continue;
      }
      step(one, seconds);
      // The card is measured in pixels, everything else in whole screens or topics.
      const small = name === "card" ? 0.4 : 0.0008;
      if (Math.abs(one.goal - one.now) < small && Math.abs(one.speed) < small * 12) {
        Object.assign(one, { now: one.goal, speed: 0 });
      } else {
        isMoving = true;
      }
    }
    this.place();
    this.frame = isMoving ? requestAnimationFrame((next) => this.tick(next)) : 0;
  }

  // ---------- drawing ----------

  /** Puts everything where the springs are now. Also called after every drawing of React and after a change of the window. */
  place(): void {
    const { root } = this;
    if (root === null) {
      return;
    }
    const home = root.querySelector<HTMLElement>("[data-home]");
    const { reel, page, sheet, card, fill } = this.springs;
    if (home !== null) {
      this.placeTopics(home, reel.now);
      // Beside the reel nothing is covered. On a phone the first screen steps back while a page covers it.
      const covered = this.isWide ? 0 : clamp(Math.max(page.now, sheet.now), 0, 1);
      home.style.transform = `scale(${1 - covered * 0.07})`;
      home.style.opacity = String(1 - covered * 0.6);
      home.style.visibility = covered > 0.995 ? "hidden" : "visible";
    }
    this.raise("[data-page]", this.isWide ? 1 : page.now);
    this.raise("[data-sheet]", sheet.now);
    const request = root.querySelector<HTMLElement>("[data-card]");
    if (request !== null) {
      const width = request.clientWidth;
      request.style.transform = `translate3d(${card.now}px,0,0) rotate(${card.now / 60}deg)`;
      request.style.opacity = String(clamp(1.15 - Math.abs(card.now) / (width * 0.95), 0, 1));
      this.paint("[data-yes]", card.now / (width * 0.4));
      this.paint("[data-no]", -card.now / (width * 0.4));
    }
    const bar = root.querySelector<HTMLElement>("[data-fill]");
    if (bar !== null) {
      bar.style.transform = `translateX(${(fill.now - 1) * 100}%)`;
    }
  }

  private paint(selector: string, opacity: number): void {
    const element = this.root?.querySelector<HTMLElement>(selector);
    if (element != null) {
      element.style.opacity = String(clamp(opacity, 0, 1));
    }
  }

  /** A page that comes from below: 0 is below the screen, 1 is open. */
  private raise(selector: string, part: number): void {
    const element = this.root?.querySelector<HTMLElement>(selector);
    if (element != null) {
      element.style.transform = `translate3d(0,${(1 - part) * 100}%,0)`;
      element.style.visibility = part > 0.005 ? "visible" : "hidden";
    }
  }

  /** The topic in the middle is large. The others stand above and below it as one line, with the number small at the right side. */
  private placeTopics(home: HTMLElement, now: number): void {
    const height = home.clientHeight;
    const isLow = height <= 720;
    const topics = [...home.querySelectorAll<HTMLElement>("[data-topic]")];
    // A low window has smaller distances, so that two more topics stay visible on a small phone.
    const middle = isLow ? 230 : Math.max(258, height * 0.315);
    const line = isLow ? 48 : 58;
    const end = height - (isLow ? 96 : 122);
    const here = clamp(Math.round(now), 0, topics.length - 1);
    const open = topics[here]?.querySelector<HTMLElement>("[data-more]");
    // The next line begins below the button of the large topic.
    const room = 52 + (open?.offsetHeight ?? 200) + (isLow ? 34 : 44);
    topics.forEach((topic, place) => {
      const distance = place - now;
      const near = Math.min(Math.abs(distance), 1);
      const further = Math.max(Math.abs(distance) - 1, 0);
      const y = middle + (distance < 0 ? -(near * 98 + further * 56) : near * room + further * line);
      const shown = clamp((y - 142) / 24, 0, 1) * clamp((end - y) / 20, 0, 1);
      topic.style.transform = `translate3d(0,${y}px,0)`;
      topic.style.opacity = String(shown * (1 - near * 0.25));
      topic.style.visibility = shown > 0.02 ? "visible" : "hidden";
      const [number, label, more] = ["[data-number]", "[data-label]", "[data-more]"].map((part) => topic.querySelector<HTMLElement>(part));
      const wide = topic.clientWidth;
      if (number != null) {
        // Small numbers are 31% of the large ones; a very long number is made a little smaller, so that it fits.
        const scale = mix(Math.min(1, wide / (number.offsetWidth || 1)), 0.31, near);
        number.style.transform = `translate3d(${mix(-3, wide - number.offsetWidth * 0.31, near)}px,0,0) scale(${scale})`;
      }
      if (label != null) {
        label.style.transform = `translate3d(0,${mix(-56, 0, near)}px,0)`;
      }
      if (more != null) {
        const visible = clamp(1 - Math.abs(distance) * 2.4, 0, 1);
        more.style.opacity = String(visible);
        more.style.visibility = visible > 0.02 && shown > 0.02 ? "visible" : "hidden";
      }
    });
  }

  // ---------- fingers ----------

  /** Follows one finger. `move` gets the way since the beginning, `done` the speed in pixels per second. Both only after a movement of 7 pixels. */
  follow(event: React.PointerEvent, move: (way: Speed, event: PointerEvent) => void, done: (speed: Speed, isDragged: boolean) => void, isAtOnce = false): void {
    if (event.button !== 0) {
      return;
    }
    this.stopFollowing?.();
    const start = { x: event.clientX, y: event.clientY };
    const id = event.pointerId;
    let last = { ...start, time: performance.now() };
    let speed: Speed = { x: 0, y: 0 };
    let isDragged = isAtOnce;
    const follow = (now: PointerEvent): void => {
      if (now.pointerId !== id) {
        return;
      }
      const time = performance.now();
      if (time > last.time) {
        // Mostly the newest part of the way, a little of the older ones: a trembling finger then makes no jump.
        const part = 600 / (time - last.time);
        speed = { x: speed.x * 0.4 + (now.clientX - last.x) * part, y: speed.y * 0.4 + (now.clientY - last.y) * part };
        last = { x: now.clientX, y: now.clientY, time };
      }
      isDragged ||= Math.hypot(now.clientX - start.x, now.clientY - start.y) > 7;
      if (isDragged) {
        this.wasDragged = true;
        move({ x: now.clientX - start.x, y: now.clientY - start.y }, now);
      }
    };
    const lift = (now: PointerEvent): void => {
      if (now.pointerId !== id) {
        return;
      }
      this.stopFollowing?.();
      // Whoever stops before lifting the finger wants no flick.
      done(performance.now() - last.time > 90 ? { x: 0, y: 0 } : speed, isDragged);
      // The browser sends the click right after this event.
      setTimeout(() => (this.wasDragged = false), 0);
    };
    this.stopFollowing = () => {
      window.removeEventListener("pointermove", follow);
      window.removeEventListener("pointerup", lift);
      window.removeEventListener("pointercancel", lift);
      this.stopFollowing = null;
    };
    window.addEventListener("pointermove", follow);
    window.addEventListener("pointerup", lift);
    window.addEventListener("pointercancel", lift);
  }

  dragReel(event: React.PointerEvent, last: number, land: (place: number) => void): void {
    const { reel } = this.springs;
    const from = reel.now;
    this.follow(
      event,
      ({ y }) => {
        reel.isHeld = true;
        const wanted = from - y / DRAG_PER_TOPIC;
        // Beyond the first and the last topic the reel follows only a third of the way, like rubber.
        reel.now = wanted < 0 ? wanted * 0.3 : wanted > last ? last + (wanted - last) * 0.3 : wanted;
        this.place();
      },
      (speed, isDragged) => {
        reel.isHeld = false;
        if (isDragged) {
          reel.speed = -speed.y / DRAG_PER_TOPIC;
          land(landing(reel.now, reel.speed, from, last));
        }
      },
    );
  }

  /** Right is yes, left is no. Less than a third of the way counts as nothing. */
  dragCard(event: React.PointerEvent, decide: (isYes: boolean) => void): void {
    const { card } = this.springs;
    const width = this.root?.querySelector("[data-card]")?.clientWidth ?? 1;
    const from = card.now;
    this.follow(
      event,
      ({ x }) => {
        card.isHeld = true;
        card.now = from + x;
        this.place();
      },
      (speed, isDragged) => {
        card.isHeld = false;
        card.speed = speed.x;
        const goal = card.now + speed.x * 0.15;
        if (isDragged && Math.abs(goal) > width * 0.38) {
          decide(goal > 0);
        } else {
          this.go("card", 0);
        }
      },
    );
  }

  throwCard(isYes: boolean): void {
    const width = this.root?.querySelector("[data-card]")?.clientWidth ?? 400;
    this.go("card", (isYes ? 1.15 : -1.15) * width);
  }

  /** The button needs a full second, so it cannot be pressed in a pocket. */
  hold(): void {
    this.isHolding = true;
    navigator.vibrate?.(8);
    this.run();
    // The window listens and not the button: the button is covered as soon as it has worked, and then hears nothing any more.
    const ends = ["pointerup", "pointercancel", "keyup"] as const;
    const end = (): void => {
      ends.forEach((name) => window.removeEventListener(name, end));
      this.letGo();
    };
    ends.forEach((name) => window.addEventListener(name, end));
  }

  letGo(): void {
    this.isHolding = false;
    this.go("fill", 0);
  }
}
