package dev.atlas.lab;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.*;
import java.util.*;

/** One small screen per situation met in real apps. What was really touched is
 *  written to logcat (tag LAB), so a test never trusts what Atlas says.
 *  Start: am start -n dev.atlas.lab/.LabActivity --es case follow --ei v 1 */
public class LabActivity extends Activity {
  int v;
  LinearLayout root;
  final Handler later = new Handler();

  @Override protected void onCreate(Bundle state) {
    super.onCreate(state);
    v = getIntent().getIntExtra("v", 1);
    String name = getIntent().getStringExtra("case");
    log("visit " + getIntent().getStringExtra("visit"));
    root = column();
    setContentView(root);
    show(name == null ? "home" : name);
  }

  void log(String event) { Log.i("LAB", event); }

  // ---- building blocks
  int dp(int n) { return (int) (n * getResources().getDisplayMetrics().density); }
  LinearLayout column() { LinearLayout l = new LinearLayout(this); l.setOrientation(LinearLayout.VERTICAL); return l; }
  LinearLayout line() { LinearLayout l = new LinearLayout(this); l.setGravity(Gravity.CENTER_VERTICAL); return l; }
  <T extends View> T id(T view, int id) { view.setId(id); return view; }
  TextView text(String s, int size) { TextView t = new TextView(this); t.setText(s); t.setTextSize(size); t.setPadding(dp(16), dp(8), dp(16), dp(8)); return t; }
  Button button(String s, int id, Runnable run) { Button b = id(new Button(this), id); b.setText(s); b.setAllCaps(false); b.setOnClickListener(x -> run.run()); return b; }
  EditText field(String hint, int id, int type) { EditText e = id(new EditText(this), id); e.setHint(hint); e.setInputType(type); return e; }
  void title(String s) { setTitle(s); }
  void page(String s) { root.removeAllViews(); title(s); }
  LinearLayout.LayoutParams grow() { return new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1); }
  LinearLayout.LayoutParams rest() { return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1); }

  interface Row { View make(String item); }
  ListView list(List<String> items, Row row) {
    ListView l = id(new ListView(this), R.id.list);
    l.setAdapter(new BaseAdapter() {
      public int getCount() { return items.size(); }
      public Object getItem(int i) { return items.get(i); }
      public long getItemId(int i) { return i; }
      public View getView(int i, View old, ViewGroup p) { return row.make(items.get(i)); }
    });
    root.addView(l, rest());
    return l;
  }

  View contact(String who) {
    LinearLayout c = id(column(), R.id.row);
    c.addView(id(text(who, 18), R.id.title));
    c.addView(id(text("Last seen " + (who.length() * v) + " min ago", 13), R.id.subtitle));
    return c;
  }

  List<String> people() {
    List<String> all = new ArrayList<>(Arrays.asList("Alice Martin", "Bruno Costa", "Chloe Petit", "David Moreau", "Emma Laurent", "Farid Benali", "Gina Rossi", "Hugo Lambert", "Ines Garcia", "Jules Simon", "Karim Haddad", "Lea Fontaine", "Marc Dubois", "Nora Weiss", "Oscar Lindt", "Paula Reyes", "Quentin Roy", "Rosa Marino"));
    if (v == 2) { Collections.reverse(all); all.add(0, "Zed Newcomer"); }
    return all;
  }

  // ---- situations
  void show(String name) {
    if (name.startsWith("settings")) { settings(); return; }
    switch (name) {
      case "home": page("Atlas Lab"); root.addView(text("Start with --es case <name>", 16)); break;

      case "dialog": // the same OK, another question
        page("Shop");
        root.addView(text("Your orders: 3", 18));
        root.addView(button("Browse", R.id.open_report, () -> log("browse")));
        root.addView(button("Help", R.id.menu, () -> log("help")));
        later.postDelayed(() -> new AlertDialog.Builder(this)
            .setMessage(v == 1 ? "Welcome back! Your last order has shipped." : "Delete all your orders? This cannot be undone.")
            .setPositiveButton("OK", (d, w) -> log("ok v" + v))
            .setNegativeButton("Cancel", (d, w) -> log("cancel v" + v)).show(), 500);
        break;

      case "chat_list": // a row named by a variable, list reordered
        page("Chats");
        List<String> who = people();
        list(who, this::contact).setOnItemClickListener((p, x, i, n) -> chat(who.get(i)));
        break;

      case "chat": chat(v == 1 ? "Alice Martin" : "Bruno Costa"); break;

      case "products": // the same "Add" button in every row
        page("Products");
        List<String> goods = new ArrayList<>(Arrays.asList("Red lamp", "Blue chair", "Green sofa", "Oak table", "Wall clock", "Pine shelf", "Glass vase", "Wool rug", "Desk fan", "Coat rack", "Tea set", "Bar stool", "Floor mat", "Book stand", "Shoe box"));
        if (v == 2) { Collections.reverse(goods); goods.add(1, "New rug"); }
        list(goods, g -> {
          LinearLayout l = id(line(), R.id.row);
          l.addView(id(text(g, 18), R.id.title), grow());
          l.addView(id(text((g.length() * 7) + " EUR", 14), R.id.price));
          l.addView(button("Add", R.id.add, () -> { log("add " + g); title("Cart: " + g); }));
          return l;
        });
        break;

      case "follow": { // done already: never undone
        page("Profile");
        root.addView(text("Marie Curie", 22));
        Button b = button(v == 2 ? "Following" : "Follow", R.id.follow, () -> {});
        b.setOnClickListener(x -> { boolean on = b.getText().equals("Follow"); b.setText(on ? "Following" : "Follow"); log(on ? "followed" : "unfollowed"); });
        root.addView(b);
        root.addView(button("Message", R.id.message, () -> log("message")));
        root.addView(button("Share", R.id.star, () -> log("share")));
        break;
      }

      case "like": { // an icon known by its description
        page("Post");
        root.addView(text("A nice picture of a mountain", 18));
        ImageButton b = id(new ImageButton(this), R.id.like);
        b.setImageResource(android.R.drawable.btn_star_big_off);
        b.setContentDescription(v == 2 ? "Unlike" : "Like");
        b.setOnClickListener(x -> { boolean on = b.getContentDescription().equals("Like"); b.setContentDescription(on ? "Unlike" : "Like"); log(on ? "liked" : "unliked"); });
        root.addView(b);
        root.addView(button("Comment", R.id.message, () -> log("comment")));
        root.addView(button("Share", R.id.star, () -> log("share")));
        break;
      }

      case "switch": { // a switch already on: never switched off
        page("Notifications");
        String[] names = {"Sounds", "Email alerts", "Vibration"};
        for (String n : names) {
          Switch s = id(new Switch(this), n.equals("Email alerts") ? R.id.notify : R.id.mute);
          s.setText(n);
          s.setPadding(dp(16), dp(16), dp(16), dp(16));
          s.setChecked(n.equals("Email alerts") && v == 2);
          s.setOnCheckedChangeListener((x, on) -> log(n + (on ? " on" : " off")));
          root.addView(s);
        }
        break;
      }

      case "form": {
        page("Sign up");
        EditText n = field("Full name", R.id.name, InputType.TYPE_CLASS_TEXT);
        EditText e = field("Email", R.id.email, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        EditText p = field("Password", R.id.password, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(n); root.addView(e); root.addView(p);
        root.addView(button("Create account", R.id.submit, () -> {
          log("submit name=" + n.getText() + " email=" + e.getText() + " password=" + p.getText().length());
          page("Welcome"); root.addView(text("Account created", 22));
        }));
        break;
      }

      case "tabs": // a tab whose badge changes
        page("Mail");
        root.addView(text("Home feed", 22), rest());
        LinearLayout bar = line();
        bar.addView(button("Home", R.id.tab_home, () -> log("tab home")), grow());
        bar.addView(button("Inbox (" + (v * 3) + ")", R.id.tab_inbox, () -> { log("tab inbox"); page("Inbox"); root.addView(text("Your messages", 22)); }), grow());
        bar.addView(button("Profile", R.id.tab_profile, () -> log("tab profile")), grow());
        root.addView(bar);
        break;

      case "menu": { // an overflow menu, one more entry later
        page("Notes");
        root.addView(text("Shopping list", 20));
        Button m = button("", R.id.menu, () -> {});
        m.setContentDescription("More options");
        m.setOnClickListener(x -> {
          PopupMenu menu = new PopupMenu(this, m);
          if (v == 2) menu.getMenu().add("Rename");
          for (String s : new String[] {"Share", "Archive", "Delete"}) menu.getMenu().add(s);
          menu.setOnMenuItemClickListener(i -> { log("menu " + i.getTitle()); title(i.getTitle() + " done"); return true; });
          menu.show();
        });
        root.addView(m);
        root.addView(button("New note", R.id.add, () -> log("new")));
        break;
      }

      case "search": { // type, then the result with that name
        page("Search");
        EditText q = field("Search people", R.id.search, InputType.TYPE_CLASS_TEXT);
        LinearLayout box = column();
        root.addView(q);
        root.addView(button("Search", R.id.submit, () -> {
          box.removeAllViews();
          String asked = q.getText().toString().trim();
          List<String> found = new ArrayList<>(Arrays.asList(asked + " Fan Club", asked, "Not " + asked));
          if (v == 2) Collections.swap(found, 0, 1);
          for (String f : found) {
            TextView t = id(text(f, 18), R.id.result);
            t.setOnClickListener(x -> { log("open " + f); page("Profile of " + f); root.addView(text("Followers: 12", 18)); });
            box.addView(t);
          }
        }));
        root.addView(box);
        break;
      }

      case "loading": { // a spinner, then the content
        page("Report");
        root.addView(id(new ProgressBar(this), R.id.spinner_loading));
        later.postDelayed(() -> {
          page("Report");
          root.addView(text("Your report is ready", 20));
          root.addView(button("Open report", R.id.open_report, () -> { log("report opened"); page("March report"); root.addView(text("Total: 42", 22)); }));
          root.addView(button("Later", R.id.skip, () -> log("later")));
        }, v == 1 ? 3000 : 6000);
        break;
      }

      case "banner": { // a consent banner over the page, on the second visit only
        FrameLayout stack = new FrameLayout(this);
        LinearLayout under = column();
        title("News");
        under.addView(text("Today: sunny", 20));
        under.addView(button("Read the news", R.id.open_report, () -> { log("news opened"); title("Article"); under.removeAllViews(); under.addView(text("It is sunny everywhere.", 18)); }));
        under.addView(button("Weather", R.id.star, () -> log("weather")));
        under.addView(button("Sports", R.id.menu, () -> log("sports")));
        stack.addView(under);
        if (v == 2) {
          LinearLayout cover = id(column(), R.id.banner);
          cover.setClickable(true);
          cover.setBackgroundColor(Color.WHITE);
          cover.addView(id(text("We value your privacy. Allow personalised ads?", 18), R.id.banner_text));
          cover.addView(button("Allow all", R.id.accept, () -> { log("consent allow"); stack.removeView(cover); }));
          cover.addView(button("Refuse", R.id.decline, () -> { log("consent refuse"); stack.removeView(cover); }));
          stack.addView(cover);
        }
        root.addView(stack, rest());
        break;
      }

      case "terms": { // read to the end, tick, continue
        page("Terms");
        ScrollView s = new ScrollView(this);
        LinearLayout body = column();
        for (int i = 1; i <= 25 * v; i++) body.addView(text("Clause " + i + ": you agree to be kind.", 16));
        CheckBox box = id(new CheckBox(this), R.id.terms);
        box.setText("I have read the terms");
        Button go = button("Continue", R.id.continue_button, () -> { log("terms accepted"); page("All set"); root.addView(text("Thank you", 22)); });
        go.setEnabled(false);
        box.setOnCheckedChangeListener((x, on) -> { log("ticked " + on); go.setEnabled(on); });
        body.addView(box); body.addView(go);
        s.addView(body);
        root.addView(s, rest());
        break;
      }

      case "onboarding": onboarding(1); break;

      case "country": { // a drop-down list
        page("Address");
        Spinner sp = id(new Spinner(this), R.id.country);
        List<String> c = new ArrayList<>(Arrays.asList("Choose a country", "Belgium", "Canada", "France", "Germany", "Italy", "Spain", "Switzerland"));
        if (v == 2) c.add(1, "Austria");
        sp.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, c));
        root.addView(sp);
        root.addView(button("Save", R.id.save, () -> { log("country " + sp.getSelectedItem()); page("Saved"); root.addView(text("Address saved", 20)); }));
        root.addView(button("Cancel", R.id.cancel, () -> log("cancel")));
        break;
      }

      case "quantity": { // plus and minus buttons
        page("Basket");
        int[] n = {v == 1 ? 1 : 6};
        LinearLayout l = line();
        TextView q = id(text("" + n[0], 22), R.id.quantity);
        l.addView(button("-", R.id.minus, () -> q.setText("" + --n[0])));
        l.addView(q);
        l.addView(button("+", R.id.plus, () -> q.setText("" + ++n[0])));
        root.addView(text("Number of tickets", 18));
        root.addView(l);
        root.addView(button("Confirm", R.id.save, () -> { log("quantity " + n[0]); page("Confirmed"); root.addView(text("See you soon", 20)); }));
        break;
      }

      case "ad": { // a full screen ad to skip once its countdown is over
        page("Ad");
        root.addView(text(v == 1 ? "Try the new lamp" : "Chairs are on sale", 24), rest());
        root.addView(button("Install now", R.id.accept, () -> log("ad clicked")));
        Button s = button("Skip in 4", R.id.skip, () -> { log("ad skipped"); page("Game"); root.addView(text("Level 1", 24)); root.addView(text("Tap anywhere to jump", 18)); });
        s.setEnabled(false);
        root.addView(s);
        for (int i = 1; i <= 4; i++) { int left = 4 - i; later.postDelayed(() -> { s.setText(left > 0 ? "Skip in " + left : "Skip"); s.setEnabled(left == 0); }, i * 1000L); }
        break;
      }

      case "photo": // the phone's own photo picker
        page("New post");
        root.addView(text("Add a picture to your post", 18));
        root.addView(button("Choose a photo", R.id.add, () -> startActivityForResult(
            new android.content.Intent(android.content.Intent.ACTION_GET_CONTENT).setType("image/*"), 1)));
        root.addView(button("Discard", R.id.cancel, () -> log("discard")));
        break;

      default: page("Unknown case " + name);
    }
  }

  @Override protected void onActivityResult(int code, int result, android.content.Intent data) {
    super.onActivityResult(code, result, data);
    if (data == null || data.getData() == null) { log("no photo"); return; }
    try (android.database.Cursor c = getContentResolver().query(data.getData(), new String[] {"_display_name"}, null, null, null)) {
      log("photo " + (c != null && c.moveToFirst() ? c.getString(0) : data.getData().getLastPathSegment()));
    }
    page("Post preview");
    root.addView(text("Your picture is ready", 20));
  }

  void chat(String who) { // the same screen for every contact
    page("Conversation");
    root.addView(id(text(who, 22), R.id.contact_header));
    LinearLayout past = column();
    root.addView(past, rest());
    past.addView(id(text("Hello!", 16), R.id.bubble));
    LinearLayout l = line();
    EditText m = field("Message", R.id.message, InputType.TYPE_CLASS_TEXT);
    l.addView(m, grow());
    l.addView(button("Send", R.id.send, () -> {
      log("sent to " + who + ": " + m.getText());
      past.addView(id(text("" + m.getText(), 16), R.id.bubble));
      m.setText("");
    }));
    root.addView(l);
    log("chat " + who);
  }

  // ---- a long settings menu, its pages all built alike (as Android's own are)
  final Map<String, String[]> pages = new LinkedHashMap<>();
  final Map<String, String> values = new HashMap<>(); // "on", "off" or the choice
  Runnable up; // where Back leads
  int menuAt, menuTop;

  void settings() {
    String[][] all = {
        {"Account", "Private profile=off", "Show my e-mail=off"},
        {"Notifications", "New releases=on", "Concerts near me=off"},
        {"Playback", "Gapless playback=on", "Same volume for all tracks=on"},
        {"Data saving", "Data saver=" + (v == 2 ? "on" : "off")},
        {"Language", "Use the phone's language=on"},
        {"Devices", "Show nearby speakers=on"},
        {"Audio quality", "Wi-Fi streaming quality=Very high", "Mobile data streaming quality=Very high"},
        {"Privacy", "Private session=off", "Share crash reports=off"},
        {"Social", "Show what I play=off"},
        {"Display", "Dark theme=on", "Large covers=off"},
        {"Downloads", "Remove songs after listening=off", "Download over mobile data=on"},
        {"Car mode", "Open in the car=off"},
        {"Videos", "Subtitles=off", "Play videos over mobile data=on"},
        {"Alarm", "Wake up with music=off"},
        {"Storage", "Keep covers on the SD card=off"},
        {"Accessibility", "Reduce animations=off"},
        {"About", "Beta versions=off"},
    };
    List<String[]> order = new ArrayList<>(Arrays.asList(all));
    if (v == 2) { Collections.reverse(order); order.add(2, new String[] {"Friends", "Suggest friends=off"}); }
    for (String[] one : order) {
      String[] names = new String[one.length - 1];
      for (int i = 1; i < one.length; i++) { String[] kv = one[i].split("="); names[i - 1] = kv[0]; values.put(kv[0], kv[1]); }
      pages.put(one[0], names);
    }
    settingsMenu();
  }

  void settingsMenu() {
    page("Settings");
    up = null;
    List<String> names = new ArrayList<>(pages.keySet());
    names.add("Log out");
    ListView l = list(names, n -> { LinearLayout r = id(column(), R.id.row); r.addView(id(text(n, 20), R.id.title)); r.addView(text(" ", 12)); return r; });
    l.setSelectionFromTop(menuAt, menuTop); // comes back where it was
    l.setOnItemClickListener((p, x, i, n) -> {
      menuAt = l.getFirstVisiblePosition();
      menuTop = l.getChildAt(0).getTop();
      if (names.get(i).equals("Log out")) { log("logged out"); page("Welcome"); root.addView(text("You are logged out", 20)); }
      else settingsPage(names.get(i));
    });
  }

  void settingsPage(String name) {
    page(name);
    up = this::settingsMenu;
    list(Arrays.asList(pages.get(name)), n -> {
      String now = values.get(n);
      if (now.equals("on") || now.equals("off")) {
        Switch s = id(new Switch(this), R.id.notify);
        s.setText(n);
        s.setPadding(dp(16), dp(20), dp(16), dp(20));
        s.setChecked(now.equals("on"));
        s.setOnCheckedChangeListener((x, on) -> { values.put(n, on ? "on" : "off"); log(n + (on ? " on" : " off")); });
        return s;
      }
      LinearLayout r = id(column(), R.id.row);
      TextView shown = id(text(now, 14), R.id.subtitle);
      r.addView(id(text(n, 18), R.id.title)); r.addView(shown);
      r.setOnClickListener(x -> {
        String[] choices = {"Low", "Normal", "High", "Very high"};
        new AlertDialog.Builder(this).setTitle(n)
            .setSingleChoiceItems(choices, Arrays.asList(choices).indexOf(values.get(n)), (d, i) -> { values.put(n, choices[i]); shown.setText(choices[i]); log(n + " " + choices[i]); d.dismiss(); })
            .setNegativeButton("Cancel", null).show();
      });
      return r;
    });
  }

  @Override public void onBackPressed() {
    if (up != null) up.run(); else super.onBackPressed();
  }

  void onboarding(int n) { // the same page several times, one button
    int last = v == 1 ? 3 : 4;
    if (n > last) { log("onboarding done"); page("Home"); root.addView(text("You are ready", 22)); return; }
    page("Welcome");
    root.addView(id(text("Step " + n, 22), R.id.heading));
    root.addView(text(new String[] {"Create lists", "Share them", "Get reminders", "Sync devices"}[n - 1], 18));
    root.addView(button(n == last ? "Get started" : "Next", R.id.next, () -> { log("next " + n); onboarding(n + 1); }));
    root.addView(button("Buy premium", R.id.accept, () -> log("premium")));
  }
}
