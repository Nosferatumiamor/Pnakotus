# Roadmap

Pnakotus 1.0 is a proof of concept: Paper Data works end to end on an ordinary office printer and scanner. The next
steps are about other media, and about getting more out of each one.

## Paper Data on A4 (current mode)

- **Double-sided printing.** The option is in the interface, greyed out for now. Printing will pause after the front
  sides, with clear instructions to put the stack back in the right way round, blank side up; reading will accept
  both sides in any order, like today.
- **Prints larger than one set.** A print holds at most 65 535 blocks (about 9 MB, 51 pages at the default
  density). Larger files will be split over several prints automatically instead of being refused.
- Guard on page count: done in 1.0 (confirmation beyond 20 pages, firm warning beyond 100).

## Microfilm mode

Kodak has announced a new microfilm range for 2027, distributed worldwide by Genus: camera negative film 1461
(16 mm and 35 mm), duplicating films 2462 and 2468, and document archiving film 1433 (16 mm). Their technical
data sheets (resolving power, density, processing, storage) are not published yet.

To do once they are:

- Take the frame format and the resolving power from the data sheets, and derive a Paper Data profile for film:
  dot size, frame layout, corner marks, parity.
- Look at storing more than one bit per dot ("colour" in the broad sense). The announced films are black and
  white; extra capacity would come from several grey levels per dot, if the film and the reader hold them
  reliably, or from a colour archival film. To be measured, not assumed.
- Reading back: film scanner or microscope camera, and what resolution it takes.

## High-definition professional printers

A separate mode next to A4 and microfilm, for professional printers with a much finer and more stable output
than office inkjets: smaller dots, more data per page. It needs its own profiles, measured on real prints and
scans, and probably a higher-resolution scanner to read them back.

## Codecs and interface

Several codecs and parts of the interface are still experimental. Improvements will come release after release.
