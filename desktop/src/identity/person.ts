/**
 * Who works at this counter now, for the screens and for `CounterSession`. Everything is read from the offline pass, so it also works
 * without internet.
 */

import type { Seller } from "../counter/session.ts";
import { mayOffline, pharmacistOnDuty, type PassContent } from "./offline_pass.ts";

/** What a sale needs to know about the person at the counter. `now`: seconds since 1970. */
export function sellerFrom(content: PassContent, now: number): Seller {
  const onDuty = pharmacistOnDuty(content, now);
  return {
    name: content.name,
    // Only the pharmacist who is on duty approves, and only at their own login. A colleague's shift is not enough.
    canApprove: onDuty !== null && onDuty.person_id === content.sub && mayOffline(content, "sale.approve"),
    pharmacist: onDuty === null ? null : `${onDuty.name}, ${onDuty.council_number}`,
  };
}
