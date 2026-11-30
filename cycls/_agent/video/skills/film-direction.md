---
name: film-direction
description: a short film from DESIGNED PICTURES (the `film` action): one idea, a photographed world, few words. For a promo, launch, greeting or brand film with no footage of its own.
---
# film-direction: the idea and the pictures, before the first call

`film` takes a storyboard and makes everything else: the pictures, their movement, where the words go, the cuts on the beat,
the sound. You never give a pixel, a size or a second. So all your work is here: what it is ABOUT, what is SEEN, what is SAID.

## 1. One idea, found in the subject
Before any shot, write one sentence: "The film is about ___, seen as ___." It must be something only this brand or this
occasion could say. Look for it in the thing itself:
- a ritual with steps (the cups of Arabic coffee have names; a fitting has three pins; bread is folded four times)
- a word that changes by one letter, rhymes or repeats, so the eye holds while the picture moves (هيف، ضيف، كيف)
- one object followed all the way (a date from the palm to the plate), one day (dawn, noon, night), one material, one hand
- the moment just before: the lid lifting, the light arriving, the first cut
Throw away the first idea if another brand could use it unchanged ("quality you can trust", "more than coffee").

## 2. `style`: one world, written once
A paragraph a photographer could light from. Name all six, concretely:
1. the place, with one thing that is only there (a Najdi mud wall with small triangular openings; a steel prep table at 5 am)
2. ONE light and where it comes from (hard late sun through one opening; a single softbox high left; one window)
3. three colours and a dark (saffron gold, ochre, burnt brown, near black)
4. the lens and distance (85mm macro, shallow focus, the background soft)
5. the materials (hand-polished brass, rough stone, raw linen)
6. the mood in two words
The same world in every shot: change what is seen, never the light or the place. Dark, plain grounds carry words best.

## 3. `see`: what each picture shows
Two to four sentences, in English, as you would brief a photographer. Say, in this order: the subject and exactly what it
looks like; what it is doing at this instant; how near, from where; what is behind it (plain, dark, far, out of focus).
- The subject stands CLEARLY APART from what is behind it, near against far: that is what makes it move with depth.
- Frozen instants are beautiful: a pour in mid-air, spices falling, steam curling, cloth lifting, sparks, a drop.
- Vary the distance: a wide or whole object, a macro, a hand, an overhead. No two shots alike in a row.
- Be exact about what people get wrong. Saudi coffee is light gold, never black, in a small cup with no handle, a third
  full, poured from a dallah with a long beak. A thobe is plain white. Say what it is NOT when it is often mistaken.
- Hands only when they mean something: one hand, doing one thing, "five natural fingers".
- Never ask for words, logos, signs, screens, packaging text, a famous person, or a real place by name that must be exact.
- A real product: pass its photo as `product` (the person agrees first), and say in `see` how it stands and is lit.

## 4. The shape
5 or 6 shots, 12 to 18 s: a hook, two or three beats of the idea, one or two wordless close shots between them, the end.
- Shot 1 is the strongest picture AND carries a word: it is the first thing seen, from its first frame.
- 2 or 3 shots have a `word` (one or two words, huge) with an optional `line` (one short line that answers it). The rest say nothing.
- The last shot is the end: a whole, calm, centred subject with a plain ground above it, where the name sits. Put the name,
  a line and the link in `end`.
- Mark the part of a word that matters with stars, and it takes the picture's own colour: *ه*يف, *Slow* brew.
- Write the words in the person's language and dialect, as someone there would say them out loud. Cut adjectives.

## 5. `move`, per shot
still: the thing in front holds, the wall behind drifts, and the WORD GOES BEHIND what stands in front (best for a word on a
shot with something tall at one side) · reveal: starts dark and the light arrives (the end, an opening) · offer: the thing
comes nearer (a hand holding something out) · push, pull: the camera nears or leaves · drift: the camera passes by, best for
things hanging or falling at different depths · rise: up past it. `steam: true` when there is steam or smoke in the picture,
`pour: true` when a liquid is being poured.

## 6. `type`, `sound`, `music`
type: heritage (warm, rounded Arabic, a serif in English: food, hospitality, tradition) · classic (naskh, fine serif: perfume,
jewellery, invitations) · modern (clean: apps, services, real estate) · bold (heavy: sport, sales, drops) · friendly (round:
families, clinics, schools) · loud (posters, street, youth).
sound: gulf (oud and darbuka on the words) · soft (a chime, a whoosh) · big (impacts) · none. music: a mood in a word or two
("calm middle-eastern", "corporate", "upbeat"), or "none".

## 7. After the call
Look at the sheet as a stranger. Is the subject what it should be, in every shot, for someone from there? Do the pictures
look like one shoot? Can each word be read in a second? A shot that is wrong is made again alone: call `film` with the same
name and the changed shot (or `redo: ["id"]` for another take). A changed word or order makes no new picture. Small things
after that are `edit`. Then `render`. When you hand it over, say once that the pictures are AI-made, and what each costs if asked.

## 8. A worked one
Brief: «ريل ١٥ ثانية لمقهى دلّة في الرياض: قهوة عربية ودلّة وتمر، ثلاث جمل قصيرة، وآخره الاسم ورابط الطلب»
Idea: the film is about being poured for, seen as the names of the cups.
```
film {name: "dalla", type: "heritage", sound: "gulf", music: "calm middle-eastern",
 style: "A Najdi house in Riyadh, late afternoon. Hand-troweled mud-plaster wall in warm ochre, small triangular openings. One light only: hard, low desert sun through one opening, the rest in deep warm shadow. Saffron gold, ochre, burnt brown, near black. 85mm macro, shallow focus, the wall far and soft. Aged hand-polished brass, rough stone, white porcelain. Calm, precious.",
 shots: [
  {id: "pour", see: "The long curved beak of an aged brass Arabic dallah enters from the upper right, tilted to pour. A thin unbroken stream of Saudi coffee falls from its tip into a small white handle-less finjan on a rough stone ledge at lower left. The coffee is light gold like saffron tea, lit from behind, never black. Steam curls. Behind, far away and soft, the dark mud wall.", word: "*ه*يف", line: "نذوقها قبلك", move: "still", steam: true, pour: true},
  {id: "spice", see: "Low macro of the open top of the same brass dallah, golden coffee turning inside. Green cardamom pods and red saffron threads are falling into it, frozen in mid-air at different distances. Steam. Near black behind.", move: "drift", steam: true},
  {id: "guest", see: "The guest's view: a Saudi host's right hand in a plain white thobe cuff holds the small finjan out toward us, a third full of golden coffee, fingers around its lower half, five natural fingers. The dallah in the other hand, low and out of focus. Dark plain wall above. No face.", word: "*ض*يف", line: "وأوّلها لك", move: "offer", steam: true},
  {id: "dates", see: "Macro of a small hammered brass plate of glossy honey-brown Sukkari dates on the stone, one torn open, its soft fibres stretching, the sun coming through them. A finjan just behind. Dark plain wall above.", word: "*ك*يف", line: "وهذي على كيفك", move: "still"},
  {id: "end", see: "The same dallah whole, upright and alone in the centre on the stone ledge, beak to the left. On the wall behind it one large clean triangle of golden sunlight, its point near the top of the frame; everything else in shadow. Symmetrical, monumental, calm.", move: "reveal"}],
 end: {name: "دلّة", line: "اطلبها من", link: "dalla.sa"}}
```
