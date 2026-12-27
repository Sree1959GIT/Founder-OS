import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  fetchProfile: vi.fn(async () => ({ first_name: "", say_as: "", spoken: "", asked: false, introduced: [], music: false })),
  putProfile: vi.fn(async (u: { music?: boolean }) => ({ music: u.music })),
}));
vi.mock("@/lib/api", async (original) => ({ ...(await original<object>()), ...api }));

import { MusicSwitch } from "@/components/panels/YouCard";

describe("B4-fix1 F16: the piano switch in Settings", () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows what "No music" saved, in words too, and turns it back on', async () => {
    render(<MusicSwitch />);
    const box = screen.getByTestId<HTMLInputElement>("music-switch");
    await waitFor(() => expect(box.disabled).toBe(false));
    expect(box.checked).toBe(false);
    expect(screen.getByText(/while the team works: off/)).toBeTruthy();
    fireEvent.click(box);
    await waitFor(() => expect(api.putProfile).toHaveBeenCalledWith({ music: true }));
    expect(screen.getByText(/while the team works: on/)).toBeTruthy();
  });

  it("a change that was not saved is taken back and said", async () => {
    api.putProfile.mockRejectedValueOnce(new Error("The backend did not answer"));
    render(<MusicSwitch />);
    const box = screen.getByTestId<HTMLInputElement>("music-switch");
    await waitFor(() => expect(box.disabled).toBe(false));
    fireEvent.click(box);
    expect((await screen.findByRole("alert")).textContent).toContain("did not answer");
    expect(box.checked).toBe(false);
  });
});
