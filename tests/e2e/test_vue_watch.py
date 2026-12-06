"""Watch together on the Vue host: a second browser follows the leader, marks together and takes over the lead
(ported from test_watch.py).
"""
import re

from playwright.sync_api import expect

from tests.e2e.test_vue_player import VIDEO, open_recording, seek_to, wait_ready

INSTALL_SOCKET_LOG = """
window.__sockets = [];
window.WebSocket = class extends WebSocket {
  constructor(...args) { super(...args); window.__sockets.push(this); }
};
"""


def position(page) -> float:
    return page.evaluate(f"{VIDEO}.currentTime")


def test_two_viewers_follow_the_leader_mark_together_and_hand_over_control(vue_ui):
    leader, _, video_id = open_recording(vue_ui, "admin")
    leader.get_by_role("button", name="Oglądaj razem").click()
    expect(leader.get_by_role("heading", name="Wspólne oglądanie")).to_be_visible()
    expect(leader.get_by_role("status").filter(has_text="Ty sterujesz")).to_be_visible()
    link = leader.get_by_label("Link do pokoju").input_value()
    assert re.search(rf"/recordings/{video_id}#room=[A-Za-z0-9_-]{{8,80}}$", link), link

    follower = vue_ui.page("coach")
    follower.add_init_script(INSTALL_SOCKET_LOG)
    follower.goto(link)
    wait_ready(follower)
    expect(follower.get_by_role("status").filter(has_text="Steruje Adam Admin")).to_be_visible()
    expect(follower.get_by_text("Odtwarzanie zsynchronizowane z prowadzącym")).to_be_visible()
    expect(follower.get_by_role("combobox", name="Prędkość odtwarzania")).to_be_disabled()
    expect(leader.locator(".q-item").filter(has_text="Cezary Trener")).to_have_count(1)
    expect(follower.locator(".q-item").filter(has_text="Adam Admin")).to_have_count(1)
    expect(follower.get_by_role("button", name="Przekaż sterowanie")).to_have_count(0)

    seek_to(leader, 20)
    leader.evaluate(f"{VIDEO}.play()")
    follower.wait_for_function(f"() => {VIDEO}.currentTime > 20.3 && !{VIDEO}.paused")
    assert abs(position(follower) - position(leader)) < 1.0
    leader.evaluate(f"{VIDEO}.playbackRate = 0.5")
    follower.wait_for_function(f"() => {VIDEO}.playbackRate === 0.5")
    leader.evaluate(f"{VIDEO}.pause()")
    follower.wait_for_function(f"() => {VIDEO}.paused && Math.abs({VIDEO}.currentTime - {position(leader)}) < 0.05")

    follower.keyboard.press(" ")  # a follower cannot start playback
    follower.wait_for_timeout(300)
    assert follower.evaluate(f"{VIDEO}.paused")
    leader.keyboard.press(".")  # a frame step reaches the follower as a paused seek
    follower.wait_for_function(f"() => Math.abs({VIDEO}.currentTime - {position(leader)}) < 0.02")

    follower.keyboard.press("z")  # a follower may mark and the leader sees it without a reload
    expect(follower.get_by_role("heading", name="Znaczniki (1)")).to_be_visible()
    expect(leader.get_by_role("heading", name="Znaczniki (1)")).to_be_visible()
    [clip] = vue_ui.server.clips_of(video_id)
    assert clip.author_id == vue_ui.server.users["coach"]

    follower.evaluate("window.__sockets[0].close()")  # a dropped connection reconnects and the leader keeps the lead
    expect(follower.get_by_role("status").filter(has_text="Połączenie przerwane")).to_be_visible()
    expect(follower.get_by_role("status").filter(has_text="Połączono")).to_be_visible()
    expect(follower.get_by_role("status").filter(has_text="Steruje Adam Admin")).to_be_visible()

    leader.get_by_role("button", name="Przekaż sterowanie").click()
    expect(follower.get_by_role("status").filter(has_text="Ty sterujesz")).to_be_visible()
    expect(follower.get_by_role("combobox", name="Prędkość odtwarzania")).to_be_enabled()
    expect(leader.get_by_role("status").filter(has_text="Steruje Cezary Trener")).to_be_visible()
    seek_to(follower, 10)
    leader.wait_for_function(f"() => Math.abs({VIDEO}.currentTime - 10) < 0.2")

    leader.get_by_role("button", name="Oglądaj samodzielnie").click()  # watching alone again
    seek_to(leader, 35)
    follower.wait_for_timeout(600)
    assert abs(position(follower) - 10) < 0.5
    leader.get_by_role("button", name="Opuść pokój").click()
    expect(leader.get_by_role("button", name="Oglądaj razem")).to_be_visible()
    expect(leader).not_to_have_url(re.compile("#room="))
    expect(follower.locator(".q-item").filter(has_text="Adam Admin")).to_have_count(0)


def test_an_outsider_may_join_the_room_but_a_closed_room_says_so(vue_ui):
    leader, _, video_id = open_recording(vue_ui, "coach")
    leader.get_by_role("button", name="Oglądaj razem").click()
    expect(leader.get_by_role("status").filter(has_text="Ty sterujesz")).to_be_visible()
    link = leader.get_by_label("Link do pokoju").input_value()

    guest = vue_ui.page("outsider")
    guest.goto(link)
    wait_ready(guest)
    expect(guest.get_by_role("status").filter(has_text="Steruje Cezary Trener")).to_be_visible()
    expect(guest.get_by_role("button", name=re.compile("Wytnij −"))).to_have_count(0)  # watching is not marking

    wrong = vue_ui.page("outsider")
    wrong.goto(f"/recordings/{video_id}#room=nie-ma-takiego-pokoju")
    wait_ready(wrong)
    expect(wrong.get_by_role("status").filter(has_text="Pokój został zamknięty")).to_be_visible()
