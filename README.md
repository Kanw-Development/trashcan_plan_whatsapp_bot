# Trash Plan WhatsApp Bot

A Home Assistant app (add-on) that sends a German message to a WhatsApp group the
day before each trash pickup: which bins go out and whose turn it is. It is the
WhatsApp version of
[trashcan_plan_signal_bot](https://github.com/Kanw-Development/trashcan_plan_signal_bot).

The pickup dates for **Hörste, Halle (Westf.), district 5** are included for 2026
and 2027. They come from the city's
[Umweltkalender](https://www.hallewestfalen.de/portal/seiten/umweltkalender-900000831-22700.html).

| Calendar | Message |
| --- | --- |
| black | ⚫ Restmüll |
| green | 🟢 Bio |
| blue | 🔵 Papier |
| yellow | 🟡 Plastik |

The red Schadstoffmobil dates are left out.

## Installation

1. In Home Assistant open the app store (Settings → Apps, "Add-ons" in older
   versions) and add the repository
   `https://github.com/Kanw-Development/trashcan_plan_whatsapp_bot`. This works
   only if the repository is public. Otherwise install the **Samba share** app,
   copy the folder `trash_plan_bot` into the `addons` network share and choose
   *Check for updates* in the store.
2. Install **Trash Plan WhatsApp Bot**, start it, and switch on *Start on boot*
   and *Show in sidebar*.
3. On the **Müllplan** page, under *WhatsApp*, press *Link WhatsApp* and scan the
   code on the phone (WhatsApp → Settings → Linked devices → Link a device).
4. Choose the group, save, send a test message.

**Which phone to link:** the messages are sent by the linked account, and WhatsApp
does not notify you about your own messages. So link someone else's phone, not that
of the person who should be reminded. The account must be a member of the group.

## Before you use it

WhatsApp has no official interface for posting to an ordinary private group. This
app uses [Baileys](https://github.com/WhiskeySockets/Baileys), which connects like
WhatsApp Web. That is not approved by WhatsApp: the linked account could be blocked,
and a change at WhatsApp can stop the bot until Baileys is updated.

The WhatsApp login is stored in the app's data and is therefore part of Home
Assistant backups. Anyone who has such a backup can use the account, so keep
backups private. *Unlink* on the page or on the phone ends the access.

## Everyday changes

Everything is on the **Müllplan** page in the Home Assistant sidebar.

| What | How |
| --- | --- |
| Time, name, text, on/off | *Message* section |
| Notice that the plan is ending: on/off, when, text | *End of the plan* section, which also shows the date it starts |
| Move, add or delete a date | Edit the row in *Plan* |
| New yearly plan | *Upload new plan* (CSV with the columns `Datum;Tonne`), check the table, save |

An uploaded plan replaces the period it covers; dates outside it stay.

## Behaviour worth knowing

- Several bins on one day come in one message.
- If the device was off at the sending time, the reminder is sent once it is back,
  until midnight.
- Failed sends are retried every 10 minutes and shown as a Home Assistant
  notification. If WhatsApp does not confirm a message, the bot tries only once
  more, so in rare cases a message can arrive twice.
- WhatsApp unlinks all linked devices if the phone is not used for about two weeks.
- The last WhatsApp messages of the plan also say that it is ending, by default
  the last two. From the first of them on, Home Assistant shows a notification
  every day until a new plan is saved. Both can be changed or switched off together under
  *End of the plan*. Several bins on one day count as one message.

## Dates for a new year

The WhatsApp group and Home Assistant tell you when the plan is about to end. The app reads
only CSV, so the city's PDF has to be converted first.

1. Download the new PDF from the city's
   [Umweltkalender page](https://www.hallewestfalen.de/portal/seiten/umweltkalender-900000831-22700.html).
2. Convert it. This needs [Python](https://www.python.org/downloads/) and a copy of
   this repository.
   - **Windows:** drag the PDF onto `tools/convert_pdf.bat`. The CSV for district 5
     appears next to the PDF, with the same name; an older one is replaced. The
     first run needs internet access. For another district run
     `tools\convert_pdf.bat umweltkalender_2028.pdf 3`.
   - **Other systems:**

     ```sh
     pip install pymupdf
     python tools/extract_halle.py 5 umweltkalender_2028.pdf > plan.csv
     ```

3. Compare a few dates with the PDF, especially around public holidays. The script
   stops if the layout of the calendar has changed; it then has to be adapted.
4. In Home Assistant open **Müllplan** → *Upload new plan (CSV)*, choose the file,
   check the table and press *Save changes*. Nothing is stored before you save.

The remaining dates of the old year stay, so you can upload the new plan early.

Alternatively replace `trash_plan_bot/app/plan.csv` and raise the version: dates
after the end of the stored plan are added on update.

## Development

Needs Python 3.13 and Node 20 or newer.

```sh
(cd trash_plan_bot/whatsapp && npm ci --ignore-scripts && node --test)
python -m unittest discover tests
DATA_DIR=.dev-data ALLOWED_CLIENT=127.0.0.1 python trash_plan_bot/app/main.py   # http://127.0.0.1:8099
```

Raise `version` in `trash_plan_bot/config.yaml` with every change, otherwise Home
Assistant does not offer the update.
