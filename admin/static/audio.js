const mic = document.querySelector("#mic");
const feedback = document.querySelector("#feedback");
const message = document.querySelector("#message");
const submitButton = message.querySelector('button:not(#mic)');
let recorder;
let timer;

function busy(value) {
  mic.disabled = value;
  submitButton.disabled = value;
}

async function transcribe(chunks, type) {
  busy(true);
  feedback.textContent = "Распознаём речь…";
  const form = new FormData();
  form.append("audio", new Blob(chunks, {type}), "voice");
  try {
    const response = await fetch("/admin/audio/transcribe", {method: "POST", body: form, signal: AbortSignal.timeout(120000)});
    const data = await response.json();
    if (!response.ok) {
      feedback.textContent = data.error || "Не удалось обработать запись.";
      return;
    }
    document.querySelector("#raw").value = data.text;
    feedback.textContent = "Проверьте текст и нажмите «Распознать событие».";
  } catch {
    feedback.textContent = "Не удалось получить расшифровку. Повторите запись или введите текст вручную.";
  } finally {
    busy(false);
  }
}

mic.onclick = async () => {
  if (recorder?.state === "recording") {
    recorder.stop();
    return;
  }
  busy(true);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    recorder = new MediaRecorder(stream);
    const chunks = [];
    recorder.ondataavailable = event => chunks.push(event.data);
    recorder.onstop = () => {
      clearInterval(timer);
      stream.getTracks().forEach(track => track.stop());
      mic.textContent = "Записать голос";
      transcribe(chunks, recorder.mimeType);
    };
    recorder.start();
    mic.disabled = false;
    mic.textContent = "Остановить запись";
    const start = Date.now();
    feedback.textContent = "Идёт запись…";
    timer = setInterval(() => {
      const elapsed = Math.floor((Date.now() - start) / 1000);
      feedback.textContent = "Идёт запись · " + elapsed + " из 60 с";
      if (elapsed >= 60 && recorder.state === "recording") recorder.stop();
    }, 500);
  } catch {
    stream?.getTracks().forEach(track => track.stop());
    busy(false);
    feedback.textContent = "Проверьте доступ к микрофону. Для записи нужен localhost или HTTPS.";
  }
};
message.onsubmit = () => {
  busy(true);
  feedback.textContent = "Разбираем сообщение…";
};
