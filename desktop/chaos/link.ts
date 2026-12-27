/**
 * A bad line between two computers. Everything goes through it, and it does what real networks do:
 *
 *     cut          nobody answers
 *     lost         the question never arrives
 *     half lost    the question arrives and is carried out, but the answer never comes back
 *     doubled      the question arrives twice
 *     late         the question arrives seconds later, when the sender has long given up and has sent something newer
 *     slow         everything takes a little longer, each time another time
 *
 * One connection carries one question and its answer, both to the cloud and to the shop's main computer. So a connection is what gets lost.
 */

import { connect, createServer, type AddressInfo, type Server, type Socket } from "node:net";

export type Faults = { lost: number; halfLost: number; doubled: number; late: number; slowestMs: number };
export const GOOD: Faults = { lost: 0, halfLost: 0, doubled: 0, late: 0, slowestMs: 0 };
export const BAD: Faults = { lost: 0.08, halfLost: 0.1, doubled: 0.08, late: 0.05, slowestMs: 60 };
const LATE_MS = 4_000;

export class Link {
  isCut = false;
  faults: Faults = BAD;
  readonly counts = { connections: 0, cut: 0, lost: 0, halfLost: 0, doubled: 0, late: 0 };
  private readonly target: () => { host: string; port: number };
  private readonly random: () => number;
  private readonly open = new Set<Socket>();
  private server: Server | undefined;
  port = 0;

  /** target: asked for every connection. random: 0 to 1, from the seed of the run. */
  constructor(target: () => { host: string; port: number }, random: () => number) {
    this.target = target;
    this.random = random;
  }

  async start(): Promise<void> {
    this.server = createServer({ allowHalfOpen: true }, (caller) => this.carry(caller));
    await new Promise<void>((done) => this.server?.listen(0, "127.0.0.1", done));
    this.port = (this.server.address() as AddressInfo).port;
  }

  /** Pulls the plug: also what is on its way is gone. */
  cut(): void {
    this.isCut = true;
    this.open.forEach((socket) => socket.destroy());
  }

  heal(): void {
    this.isCut = false;
  }

  close(): void {
    this.cut();
    this.server?.close();
  }

  private keep(socket: Socket): Socket {
    this.open.add(socket);
    socket.on("close", () => this.open.delete(socket));
    socket.on("error", () => socket.destroy());
    return socket;
  }

  private carry(caller: Socket): void {
    this.keep(caller);
    this.counts.connections += 1;
    if (this.isCut) {
      this.counts.cut += 1;
      caller.destroy();
      return;
    }
    const { lost, halfLost, doubled, late, slowestMs } = this.faults;
    const chance = this.random();
    const delay = this.random() * slowestMs;
    if (chance < lost) {
      this.counts.lost += 1;
      caller.destroy();
    } else if (chance < lost + halfLost) {
      this.counts.halfLost += 1;
      this.forward(caller, delay, false);
    } else if (chance < lost + halfLost + doubled) {
      this.counts.doubled += 1;
      this.forward(caller, delay, true);
      this.forward(caller, delay + 5, false);
    } else if (chance < lost + halfLost + doubled + late) {
      this.counts.late += 1;
      this.forward(caller, LATE_MS, false);
      setTimeout(() => caller.destroy(), LATE_MS / 4);
    } else {
      this.forward(caller, delay, true);
    }
  }

  /** Passes the bytes on after a delay. isAnswered false: the answer is thrown away. */
  private forward(caller: Socket, delay: number, isAnswered: boolean): void {
    const pieces: Buffer[] = [];
    let far: Socket | null = null;
    caller.on("data", (piece: Buffer) => (far === null ? pieces.push(piece) : far.write(piece)));
    setTimeout(() => {
      if (this.isCut) {
        return;
      }
      const { host, port } = this.target();
      far = this.keep(connect({ host, port }));
      pieces.forEach((piece) => far?.write(piece));
      const reached = far;
      if (isAnswered) {
        reached.on("data", (piece: Buffer) => caller.write(piece));
        reached.on("close", () => caller.end());
      } else {
        reached.on("data", () => {
          caller.destroy(); // Carried out, but the sender does not hear of it.
          reached.destroy();
        });
      }
    }, delay);
  }
}
