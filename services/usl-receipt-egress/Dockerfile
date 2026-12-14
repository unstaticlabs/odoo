FROM golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34 AS build
ARG SMOKESCREEN_COMMIT=dfc1430b2d14ecbe2624d1805314ec34deaa320f
ADD https://codeload.github.com/stripe/smokescreen/tar.gz/dfc1430b2d14ecbe2624d1805314ec34deaa320f /tmp/smokescreen.tar.gz
RUN echo "2b1c36ce711e56da9a2a7b3a571b87159d032523f8d7c65d8c69894bc1575ce5  /tmp/smokescreen.tar.gz" | sha256sum --check \
    && mkdir /src \
    && tar --extract --gzip --file /tmp/smokescreen.tar.gz --directory /src --strip-components=1
COPY services/usl-receipt-egress/port-443-only.patch /tmp/port-443-only.patch
RUN cd /src \
    && git apply --unidiff-zero /tmp/port-443-only.patch \
    && CGO_ENABLED=0 go build -mod=vendor -trimpath -ldflags='-s -w' -o /smokescreen .

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /smokescreen /usr/local/bin/smokescreen
USER nonroot:nonroot
ENTRYPOINT ["/usr/local/bin/smokescreen", "--listen-ip", "0.0.0.0", "--listen-port", "4750", "--timeout", "10s", "--dns-timeout", "5s", "--max-concurrent-requests", "12", "--max-request-rate", "20", "--max-request-burst", "30", "--max-concurrent-connect-tunnels", "8", "--additional-error-message-on-deny", "Receipt egress policy denied the destination"]
