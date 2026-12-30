// The longer sentences on the pages. Names and descriptions of settings are in settings.json.
const TEXT = {
  scene: "Every setting is compared on the same moment of a replay. Choose one that shows what you want back. Each scene keeps its own results.",
  before: [
    "Deadlock opens for each test and closes again afterwards. A test takes a few minutes, and you have to leave the PC alone while it runs.",
    "It can't queue for a match while it's open for a test.",
    "Your friends can see you in Deadlock during a test, because it signs in to Steam.",
    "Your config is copied before every test and put back after it.",
    "During a test, other programs on this PC could send commands to Deadlock. Your firewall keeps other computers out.",
  ],
  noChange: "No cost and no difference in the picture can mean the game ignores this setting.",
  noise: (ms, tooSmall) => `Two tests of the same thing can differ by about ${ms} ms. Costs smaller than that show as "${tooSmall}".`,
  clip: "Each side plays at the average frame rate it was measured at. Stutters don't show, and your monitor has to be fast enough to show the difference.",
  slowClip: "The recording missed frames, so this clip looks choppier than the game did. Go by the numbers.",
  marks: "To reach an FPS mark, the bar has to end before it.",
  save: "Saving changes only the settings listed here. The rest of your config and video settings stays as it is.",
  changed: "You've changed this list since you last saved.",
  savedNow: "Saved. It applies the next time you open Deadlock.",
  undone: "The save was undone. Your old settings are back.",
  all: "Pick a value and it joins the list on the Compare page. Test it there, then keep it if you like it.",
  ignored: {
    gone: "Deadlock doesn't have this setting anymore.",
    locked: "Deadlock doesn't let a config change this one.",
    video: "Your video menu decides this one. Change it under Video menu.",
  },
  notHere: "Screen size, monitor, V-Sync and the FPS limit aren't here, because a test sets its own. Change those in Deadlock.",
  closed: "You can close this page. Open Deadlock normally to play.",
};
