/**
 * Prints a whole page from the cloud, such as a register, on the normal A4 printer. Windows then shows its usual window for printing.
 *
 * The page goes into an invisible frame. "sandbox" forbids scripts in it: the page only contains text, and it stays that way even if
 * somebody manages to write a script into the name of a patient. "allow-same-origin" is needed so that we may call print() from outside.
 */
export function printPage(html: string): Promise<void> {
  return new Promise((done, fail) => {
    const frame = document.createElement("iframe");
    frame.setAttribute("sandbox", "allow-same-origin allow-modals");
    frame.title = "Page to print";
    frame.style.cssText = "position:fixed;width:0;height:0;border:0;visibility:hidden";
    frame.addEventListener("load", () => {
      const page = frame.contentWindow;
      if (page === null) {
        fail(new Error("the page could not be opened"));
        return;
      }
      page.addEventListener("afterprint", () => frame.remove());
      page.print();
      done();
    });
    frame.srcdoc = html;
    document.body.append(frame);
  });
}
