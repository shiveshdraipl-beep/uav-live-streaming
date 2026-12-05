import { useEffect, useRef, useState } from "react";

type Props = {
  whepUrl: string;
  path: string;
  playbackToken: string;
};

function waitForIceGathering(peer: RTCPeerConnection) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise<void>((resolve) => {
    const timeout = window.setTimeout(resolve, 10000);
    const complete = () => {
      if (peer.iceGatheringState === "complete") {
        window.clearTimeout(timeout);
        peer.removeEventListener("icegatheringstatechange", complete);
        resolve();
      }
    };
    peer.addEventListener("icegatheringstatechange", complete);
  });
}

export default function WebRtcPlayer({ whepUrl, path, playbackToken }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const tokenRef = useRef(playbackToken);
  const [state, setState] = useState("Connecting to authorized stream");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    tokenRef.current = playbackToken;
  }, [playbackToken]);

  useEffect(() => {
    let cancelled = false;
    let peer: RTCPeerConnection | null = null;
    let resourceUrl = "";
    let retryTimer = 0;
    const controller = new AbortController();
    const endpoint = `${whepUrl.replace(/\/+$/, "")}/${encodeURIComponent(path)}/whep`;

    async function connect() {
      peer = new RTCPeerConnection();
      peer.addTransceiver("video", { direction: "recvonly" });
      peer.addTransceiver("audio", { direction: "recvonly" });
      peer.ontrack = (event) => {
        if (videoRef.current) videoRef.current.srcObject = event.streams[0];
      };
      peer.onconnectionstatechange = () => {
        if (!cancelled) {
          setState(peer?.connectionState === "connected" ? "Live stream connected" : `WebRTC ${peer?.connectionState ?? "connecting"}`);
          if (peer?.connectionState === "failed" || peer?.connectionState === "disconnected") {
            retryTimer = window.setTimeout(() => setAttempt((value) => value + 1), 2500);
          }
        }
      };
      const offer = await peer.createOffer();
      await peer.setLocalDescription(offer);
      await waitForIceGathering(peer);
      if (cancelled || !peer.localDescription) return;
      const credentials = btoa(`uav_dashboard:${tokenRef.current}`);
      const response = await fetch(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/sdp",
          Authorization: `Basic ${credentials}`,
        },
        body: peer.localDescription.sdp,
        signal: controller.signal,
      });
      if (!response.ok) throw new Error(`Media authorization or WHEP request failed (${response.status})`);
      resourceUrl = response.headers.get("Location") ?? "";
      const answer = await response.text();
      await peer.setRemoteDescription({ type: "answer", sdp: answer });
    }

    setState("Connecting to authorized stream");
    connect().catch((error: unknown) => {
      if (!cancelled && !(error instanceof DOMException && error.name === "AbortError")) {
        setState(error instanceof Error ? error.message : "Unable to connect to stream");
        retryTimer = window.setTimeout(() => setAttempt((value) => value + 1), 5000);
      }
    });

    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(retryTimer);
      if (peer) peer.close();
      if (resourceUrl) {
        void fetch(new URL(resourceUrl, endpoint), {
          method: "DELETE",
          headers: { Authorization: `Basic ${btoa(`uav_dashboard:${tokenRef.current}`)}` },
        });
      }
    };
  }, [whepUrl, path, attempt]);

  return (
    <div className="relative aspect-video overflow-hidden bg-black">
      <video ref={videoRef} autoPlay muted playsInline className="h-full w-full object-contain" />
      <div className="absolute bottom-3 left-3 flex items-center gap-2 rounded bg-black/70 px-3 py-1.5 font-mono text-xs text-white">
        <span className="h-2 w-2 rounded-full bg-signal shadow-[0_0_8px_#b8f34a]" />
        {state}
      </div>
    </div>
  );
}
